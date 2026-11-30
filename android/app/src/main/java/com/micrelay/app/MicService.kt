package com.micrelay.app

import android.annotation.SuppressLint
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.graphics.drawable.Icon
import android.net.wifi.WifiManager
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import android.os.Process
import android.provider.Settings
import java.io.IOException
import kotlin.math.log10
import kotlin.math.max

/**
 * Foreground service that owns the microphone and the network server.
 * Runs while the user has pressed Start, also with the screen off.
 */
class MicService : Service() {

    companion object {
        const val ACTION_START = "com.micrelay.app.action.START"
        const val ACTION_STOP = "com.micrelay.app.action.STOP"
        const val ACTION_TOGGLE_MUTE = "com.micrelay.app.action.TOGGLE_MUTE"
        const val ACTION_SET_MODE = "com.micrelay.app.action.SET_MODE"
        const val EXTRA_MODE = "mode"

        private const val CHANNEL_ID = "micrelay"
        private const val NOTIFICATION_ID = 1
    }

    @Volatile private var server: RelayServer? = null
    @Volatile private var capturing = false
    @Volatile private var mode = Prefs.MODE_STANDARD
    private var captureThread: Thread? = null
    private var wakeLock: PowerManager.WakeLock? = null
    private val wifiLocks = ArrayList<WifiManager.WifiLock>()
    private var multicastLock: WifiManager.MulticastLock? = null

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        createNotificationChannel()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val action = intent?.action
        if (action == ACTION_START) {
            start()
            return START_NOT_STICKY
        }
        if (server == null) {
            // Not running (e.g. a stale notification button): nothing to do.
            stopSelf()
            return START_NOT_STICKY
        }
        when (action) {
            ACTION_STOP -> {
                shutdown()
                stopSelf()
            }
            ACTION_TOGGLE_MUTE -> {
                RelayState.muted = !RelayState.muted
                refreshNotification()
            }
            ACTION_SET_MODE -> mode = intent?.getIntExtra(EXTRA_MODE, mode) ?: mode
        }
        return START_NOT_STICKY
    }

    override fun onDestroy() {
        shutdown()
        super.onDestroy()
    }

    // ------------------------------------------------------------------------------

    private fun start() {
        // startForeground() must come quickly after startForegroundService(), even if already running.
        if (!goForeground()) {
            stopSelf()
            return
        }
        if (server != null) return

        RelayState.error = null
        mode = Prefs.mode(this)
        val srv = RelayServer(
            port = RelayServer.DEFAULT_PORT,
            deviceId = Prefs.deviceId(this),
            deviceName = deviceName(),
            pairingCode = { Prefs.code(this) },
            listener = { clients ->
                RelayState.client = if (clients.isEmpty()) null else clients.joinToString(", ") { it.description }
                refreshNotification()
            },
        )
        try {
            srv.start()
        } catch (e: IOException) {
            RelayState.error = getString(R.string.error_port, RelayServer.DEFAULT_PORT, e.message ?: "")
            stopForegroundCompat()
            stopSelf()
            return
        }
        server = srv
        acquireLocks()
        capturing = true
        captureThread = Thread({ captureLoop(srv) }, "MicRelay-capture").also { it.start() }
        RelayState.running = true
        refreshNotification()
    }

    private fun shutdown() {
        val srv = server ?: return
        capturing = false
        try {
            captureThread?.join(1500) // the capture thread says goodbye to the PC before exiting
        } catch (e: InterruptedException) {
        }
        captureThread = null
        srv.stop()
        server = null
        releaseLocks()
        RelayState.running = false
        RelayState.client = null
        RelayState.levelDb = -90f
        stopForegroundCompat()
    }

    private fun captureLoop(srv: RelayServer) {
        raiseThreadPriority()
        val buf = ByteArray(RelayServer.MAX_FRAME_BYTES)
        var mic: Mic? = null
        var micMode = -1
        var level = -90f
        try {
            while (capturing) {
                try {
                    val wanted = mode
                    var m = mic
                    if (m == null || wanted != micMode) {
                        m?.release()
                        m = Mic.open(this, wanted)
                        mic = m
                        micMode = wanted
                        if (m == null) {
                            srv.micError = true
                            RelayState.error = getString(R.string.error_mic)
                            Thread.sleep(1000)
                            continue
                        }
                        srv.micError = false
                        srv.sampleRate = m.sampleRate
                        RelayState.error = null
                        RelayState.sampleRate = m.sampleRate
                        RelayState.sourceName = m.sourceName
                    }
                    val len = m.frameBytes
                    if (!m.readFully(buf, len)) {
                        m.release()
                        mic = null
                        Thread.sleep(200)
                        continue
                    }
                    val peak = peakOf(buf, len)
                    val db = if (peak > 0) 20f * log10(peak / 32768f) else -90f
                    level = max(db, level - 0.5f) // fast attack, slow release for the meter
                    RelayState.levelDb = level
                    val muted = RelayState.muted
                    srv.muted = muted
                    srv.sendAudio(buf, 0, len, m.sampleRate, muted)
                } catch (e: RuntimeException) {
                    // e.g. the audio system died: reopen the microphone shortly
                    RelayState.error = getString(R.string.error_mic)
                    mic?.release()
                    mic = null
                    Thread.sleep(500)
                }
            }
        } catch (e: InterruptedException) {
            // shutting down
        } finally {
            mic?.release()
            srv.sayGoodbye()
        }
    }

    /** Audio threads should run at high priority; some devices refuse the highest level. */
    private fun raiseThreadPriority() {
        for (priority in intArrayOf(Process.THREAD_PRIORITY_URGENT_AUDIO, Process.THREAD_PRIORITY_AUDIO)) {
            try {
                Process.setThreadPriority(priority)
                return
            } catch (e: RuntimeException) {
                // SecurityException / IllegalArgumentException: try the next level
            }
        }
    }

    private fun peakOf(buf: ByteArray, len: Int): Float {
        var peak = 0
        var i = 0
        while (i + 1 < len) {
            val v = (buf[i].toInt() and 0xFF) or (buf[i + 1].toInt() shl 8) // little-endian 16-bit
            val a = if (v < 0) -v else v
            if (a > peak) peak = a
            i += 2
        }
        return peak.toFloat()
    }

    // --- notification ---------------------------------------------------------------

    private fun goForeground(): Boolean = try {
        val n = buildNotification()
        if (Build.VERSION.SDK_INT >= 30) {
            startForeground(NOTIFICATION_ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE)
        } else {
            startForeground(NOTIFICATION_ID, n)
        }
        true
    } catch (e: Exception) {
        RelayState.error = getString(R.string.error_service, e.message ?: e.javaClass.simpleName)
        false
    }

    private fun refreshNotification() {
        if (server == null) return
        try {
            (getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager)
                .notify(NOTIFICATION_ID, buildNotification())
        } catch (e: RuntimeException) {
        }
    }

    private fun createNotificationChannel() {
        if (Build.VERSION.SDK_INT >= 26) {
            val channel = NotificationChannel(CHANNEL_ID, getString(R.string.channel_name), NotificationManager.IMPORTANCE_LOW)
            channel.setShowBadge(false)
            (getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager).createNotificationChannel(channel)
        }
    }

    private fun buildNotification(): Notification {
        val flags = PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        val open = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java), flags)
        val stop = PendingIntent.getService(this, 1, Intent(this, MicService::class.java).setAction(ACTION_STOP), flags)
        val mute = PendingIntent.getService(this, 2, Intent(this, MicService::class.java).setAction(ACTION_TOGGLE_MUTE), flags)

        val client = RelayState.client
        val title = when {
            client == null -> getString(R.string.notif_waiting)
            RelayState.muted -> getString(R.string.notif_muted)
            else -> getString(R.string.notif_streaming)
        }
        val text = client ?: getString(R.string.notif_waiting_detail,
            NetUtil.localAddresses().firstOrNull()?.address ?: "—", Prefs.formatCode(Prefs.code(this)))

        val icon = Icon.createWithResource(this, R.drawable.ic_stat_mic)
        val b = newBuilder()
            .setSmallIcon(R.drawable.ic_stat_mic)
            .setContentTitle(title)
            .setContentText(text)
            .setContentIntent(open)
            .setOngoing(true)
            .setOnlyAlertOnce(true)
            .setShowWhen(false)
            .setCategory(Notification.CATEGORY_SERVICE)
            .addAction(Notification.Action.Builder(icon,
                getString(if (RelayState.muted) R.string.unmute else R.string.mute), mute).build())
            .addAction(Notification.Action.Builder(icon, getString(R.string.stop), stop).build())
        if (Build.VERSION.SDK_INT >= 31) {
            b.setForegroundServiceBehavior(Notification.FOREGROUND_SERVICE_IMMEDIATE)
        }
        return b.build()
    }

    @Suppress("DEPRECATION")
    private fun newBuilder(): Notification.Builder =
        if (Build.VERSION.SDK_INT >= 26) Notification.Builder(this, CHANNEL_ID) else Notification.Builder(this)

    @Suppress("DEPRECATION")
    private fun stopForegroundCompat() {
        if (Build.VERSION.SDK_INT >= 24) stopForeground(Service.STOP_FOREGROUND_REMOVE) else stopForeground(true)
    }

    // --- locks: keep CPU and Wi-Fi awake while streaming -------------------------------

    @SuppressLint("WakelockTimeout")
    @Suppress("DEPRECATION")
    private fun acquireLocks() {
        try {
            val pm = getSystemService(Context.POWER_SERVICE) as PowerManager
            wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "MicRelay:stream").apply {
                setReferenceCounted(false)
                acquire()
            }
        } catch (e: RuntimeException) {
        }
        val wm = applicationContext.getSystemService(Context.WIFI_SERVICE) as WifiManager
        val modes = if (Build.VERSION.SDK_INT >= 29) {
            intArrayOf(WifiManager.WIFI_MODE_FULL_LOW_LATENCY, WifiManager.WIFI_MODE_FULL_HIGH_PERF)
        } else {
            intArrayOf(WifiManager.WIFI_MODE_FULL_HIGH_PERF)
        }
        for (m in modes) {
            try {
                val lock = wm.createWifiLock(m, "MicRelay")
                lock.setReferenceCounted(false)
                lock.acquire()
                wifiLocks.add(lock)
            } catch (e: RuntimeException) {
            }
        }
        try {
            multicastLock = wm.createMulticastLock("MicRelay").apply {
                setReferenceCounted(false)
                acquire()
            }
        } catch (e: RuntimeException) {
        }
    }

    private fun releaseLocks() {
        try {
            wakeLock?.let { if (it.isHeld) it.release() }
        } catch (e: RuntimeException) {
        }
        wakeLock = null
        for (lock in wifiLocks) {
            try {
                if (lock.isHeld) lock.release()
            } catch (e: RuntimeException) {
            }
        }
        wifiLocks.clear()
        try {
            multicastLock?.let { if (it.isHeld) it.release() }
        } catch (e: RuntimeException) {
        }
        multicastLock = null
    }

    private fun deviceName(): String {
        val userName = if (Build.VERSION.SDK_INT >= 25) {
            Settings.Global.getString(contentResolver, Settings.Global.DEVICE_NAME)
        } else {
            null
        }
        if (!userName.isNullOrBlank()) return userName
        val maker = Build.MANUFACTURER ?: ""
        val model = Build.MODEL ?: "Android phone"
        return if (model.startsWith(maker, ignoreCase = true)) model
        else "${maker.replaceFirstChar { it.uppercase() }} $model".trim()
    }
}
