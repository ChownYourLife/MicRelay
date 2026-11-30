package com.micrelay.app

import android.Manifest
import android.app.Activity
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.view.View
import android.view.WindowInsets
import android.view.WindowInsetsController
import android.view.WindowManager
import android.widget.AdapterView
import android.widget.ArrayAdapter
import android.widget.Button
import android.widget.ProgressBar
import android.widget.Spinner
import android.widget.Switch
import android.widget.TextView
import android.widget.Toast
import kotlin.random.Random

class MainActivity : Activity() {

    private companion object {
        const val REQUEST_PERMISSIONS = 1
        const val REFRESH_MS = 100L
        const val ADDRESS_REFRESH_MS = 2000L
        const val DIM_AFTER_MS = 30_000L       // darken the kept-on screen after this long untouched
        const val SHIFT_EVERY_MS = 60_000L     // move the dark-screen text now and then (OLED burn-in)
    }

    private lateinit var statusText: TextView
    private lateinit var detailText: TextView
    private lateinit var levelBar: ProgressBar
    private lateinit var formatText: TextView
    private lateinit var addressText: TextView
    private lateinit var otherAddressesText: TextView
    private lateinit var codeText: TextView
    private lateinit var modeSpinner: Spinner
    private lateinit var muteSwitch: Switch
    private lateinit var keepAwakeSwitch: Switch
    private lateinit var startButton: Button
    private lateinit var dimOverlay: View
    private lateinit var dimContent: View
    private lateinit var dimStatus: TextView
    private lateinit var dimLevel: ProgressBar

    private val handler = Handler(Looper.getMainLooper())
    private var lastAddressRefresh = 0L
    private var updatingViews = false
    private var lastInteraction = 0L
    private var keepingScreenOn = false
    private var dimmed = false
    private var lastShift = 0L

    private val ticker = object : Runnable {
        override fun run() {
            refresh()
            handler.postDelayed(this, REFRESH_MS)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)

        statusText = findViewById(R.id.status)
        detailText = findViewById(R.id.detail)
        levelBar = findViewById(R.id.level)
        formatText = findViewById(R.id.format)
        addressText = findViewById(R.id.address)
        otherAddressesText = findViewById(R.id.other_addresses)
        codeText = findViewById(R.id.code)
        modeSpinner = findViewById(R.id.mode)
        muteSwitch = findViewById(R.id.mute)
        keepAwakeSwitch = findViewById(R.id.keep_awake)
        startButton = findViewById(R.id.start_stop)
        dimOverlay = findViewById(R.id.dim_overlay)
        dimContent = findViewById(R.id.dim_content)
        dimStatus = findViewById(R.id.dim_status)
        dimLevel = findViewById(R.id.dim_level)

        val modes = arrayOf(getString(R.string.mode_standard), getString(R.string.mode_voice), getString(R.string.mode_raw))
        val adapter = ArrayAdapter(this, android.R.layout.simple_spinner_item, modes)
        adapter.setDropDownViewResource(android.R.layout.simple_spinner_dropdown_item)
        modeSpinner.adapter = adapter
        modeSpinner.setSelection(Prefs.mode(this))
        modeSpinner.onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
            override fun onItemSelected(parent: AdapterView<*>?, view: View?, position: Int, id: Long) {
                if (position == Prefs.mode(this@MainActivity)) return
                Prefs.setMode(this@MainActivity, position)
                if (RelayState.running) {
                    startService(serviceIntent(MicService.ACTION_SET_MODE).putExtra(MicService.EXTRA_MODE, position))
                }
            }

            override fun onNothingSelected(parent: AdapterView<*>?) {}
        }

        muteSwitch.setOnCheckedChangeListener { _, checked ->
            if (updatingViews || checked == RelayState.muted) return@setOnCheckedChangeListener
            if (RelayState.running) {
                startService(serviceIntent(MicService.ACTION_TOGGLE_MUTE)) // also updates the notification
            } else {
                RelayState.muted = checked
            }
        }

        keepAwakeSwitch.isChecked = Prefs.keepAwake(this)
        keepAwakeSwitch.setOnCheckedChangeListener { _, checked ->
            Prefs.setKeepAwake(this, checked)
            if (!checked) undim()
        }
        dimOverlay.setOnClickListener { undim() }

        startButton.setOnClickListener {
            if (RelayState.running) startService(serviceIntent(MicService.ACTION_STOP)) else startRelay()
        }

        codeText.setOnLongClickListener {
            Prefs.regenerateCode(this)
            showCode()
            Toast.makeText(this, R.string.code_changed, Toast.LENGTH_LONG).show()
            true
        }
        showCode()
    }

    override fun onResume() {
        super.onResume()
        lastAddressRefresh = 0L
        undim()
        handler.post(ticker)
    }

    override fun onPause() {
        handler.removeCallbacks(ticker)
        undim()
        super.onPause()
    }

    override fun onUserInteraction() {
        super.onUserInteraction()
        lastInteraction = SystemClock.elapsedRealtime()
    }

    @Deprecated("Back while dark only wakes the screen")
    override fun onBackPressed() {
        if (dimmed) undim() else @Suppress("DEPRECATION") super.onBackPressed()
    }

    // --- starting the service ---------------------------------------------------------------

    private fun serviceIntent(action: String): Intent = Intent(this, MicService::class.java).setAction(action)

    private fun startRelay() {
        val needed = ArrayList<String>()
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            needed.add(Manifest.permission.RECORD_AUDIO)
        }
        if (Build.VERSION.SDK_INT >= 33 &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) {
            needed.add(Manifest.permission.POST_NOTIFICATIONS)
        }
        if (needed.isEmpty()) launchService() else requestPermissions(needed.toTypedArray(), REQUEST_PERMISSIONS)
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode != REQUEST_PERMISSIONS) return
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
            launchService() // works without the notification permission too
        } else {
            Toast.makeText(this, R.string.mic_permission_needed, Toast.LENGTH_LONG).show()
        }
    }

    private fun launchService() {
        RelayState.error = null
        val intent = serviceIntent(MicService.ACTION_START)
        if (Build.VERSION.SDK_INT >= 26) startForegroundService(intent) else startService(intent)
    }

    // --- screen updates ---------------------------------------------------------------------

    private fun showCode() {
        codeText.text = Prefs.formatCode(Prefs.code(this))
    }

    private fun refresh() {
        val running = RelayState.running
        val client = RelayState.client
        val error = RelayState.error

        statusText.text = getString(
            when {
                !running -> R.string.status_stopped
                client != null -> R.string.status_streaming
                else -> R.string.status_waiting
            }
        )
        statusText.setTextColor(
            getColor(
                when {
                    !running -> R.color.status_idle
                    client != null -> R.color.status_ok
                    else -> R.color.status_waiting
                }
            )
        )
        detailText.text = when {
            error != null -> error
            !running -> getString(R.string.detail_stopped)
            client != null -> getString(R.string.detail_streaming, client)
            else -> getString(R.string.detail_waiting)
        }
        detailText.setTextColor(getColor(if (error != null) R.color.status_error else R.color.text_secondary))

        val db = if (running) RelayState.levelDb else -90f
        levelBar.progress = ((db + 60f) / 60f * 100f).toInt().coerceIn(0, 100)
        val rate = RelayState.sampleRate
        val source = RelayState.sourceName
        formatText.text = if (running && rate > 0 && source != null) {
            getString(R.string.format_info, rate / 1000f, source)
        } else {
            ""
        }

        startButton.text = getString(if (running) R.string.stop else R.string.start)
        updatingViews = true
        muteSwitch.isChecked = RelayState.muted
        updatingViews = false

        val now = SystemClock.elapsedRealtime()
        if (now - lastAddressRefresh >= ADDRESS_REFRESH_MS) {
            lastAddressRefresh = now
            showAddresses()
        }
        updateScreen(running, now)
    }

    // --- keeping the screen on ------------------------------------------------------------------
    // With the screen off, Android puts Wi-Fi into power save, which makes the audio choppy.
    // The low-latency Wi-Fi lock MicService holds only works while this screen is visible and
    // on, so while running we keep it on, and turn it into a black, minimum-brightness screen
    // after a while so it costs almost no battery.

    private fun updateScreen(running: Boolean, now: Long) {
        val keepOn = running && keepAwakeSwitch.isChecked
        if (keepOn != keepingScreenOn) {
            keepingScreenOn = keepOn
            if (keepOn) {
                window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
            } else {
                window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
            }
        }
        if (!keepOn) {
            if (dimmed) undim()
            return
        }
        if (!dimmed && now - lastInteraction >= DIM_AFTER_MS) dim()
        if (dimmed) {
            dimStatus.text = statusText.text
            dimLevel.progress = levelBar.progress
            if (now - lastShift >= SHIFT_EVERY_MS) {
                lastShift = now
                val range = 48f * resources.displayMetrics.density
                dimContent.translationX = (Random.nextFloat() - 0.5f) * 2f * range
                dimContent.translationY = (Random.nextFloat() - 0.5f) * 2f * range
            }
        }
    }

    private fun dim() {
        dimmed = true
        lastShift = SystemClock.elapsedRealtime()
        dimStatus.text = statusText.text
        dimOverlay.visibility = View.VISIBLE
        setBrightness(0.01f)
        setSystemBarsHidden(true)
    }

    private fun undim() {
        lastInteraction = SystemClock.elapsedRealtime()
        if (!dimmed) return
        dimmed = false
        dimOverlay.visibility = View.GONE
        setBrightness(WindowManager.LayoutParams.BRIGHTNESS_OVERRIDE_NONE)
        setSystemBarsHidden(false)
    }

    private fun setBrightness(value: Float) {
        val attrs = window.attributes
        attrs.screenBrightness = value
        window.attributes = attrs
    }

    @Suppress("DEPRECATION")
    private fun setSystemBarsHidden(hidden: Boolean) {
        if (Build.VERSION.SDK_INT >= 30) {
            val controller = window.insetsController ?: return
            if (hidden) {
                controller.systemBarsBehavior = WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
                controller.hide(WindowInsets.Type.systemBars())
            } else {
                controller.show(WindowInsets.Type.systemBars())
            }
        } else {
            window.decorView.systemUiVisibility = if (hidden) {
                View.SYSTEM_UI_FLAG_FULLSCREEN or View.SYSTEM_UI_FLAG_HIDE_NAVIGATION or
                    View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
            } else {
                View.SYSTEM_UI_FLAG_VISIBLE
            }
        }
    }

    private fun showAddresses() {
        val addresses = NetUtil.localAddresses()
        if (addresses.isEmpty()) {
            addressText.text = getString(R.string.no_network)
            otherAddressesText.visibility = View.GONE
            return
        }
        addressText.text = addresses[0].address
        if (addresses.size > 1) {
            otherAddressesText.text = addresses.drop(1).joinToString("\n") { getString(R.string.other_address, it.address, it.iface) }
            otherAddressesText.visibility = View.VISIBLE
        } else {
            otherAddressesText.visibility = View.GONE
        }
    }
}
