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
import android.widget.AdapterView
import android.widget.ArrayAdapter
import android.widget.Button
import android.widget.ProgressBar
import android.widget.Spinner
import android.widget.Switch
import android.widget.TextView
import android.widget.Toast

class MainActivity : Activity() {

    private companion object {
        const val REQUEST_PERMISSIONS = 1
        const val REFRESH_MS = 100L
        const val ADDRESS_REFRESH_MS = 2000L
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
    private lateinit var startButton: Button

    private val handler = Handler(Looper.getMainLooper())
    private var lastAddressRefresh = 0L
    private var updatingViews = false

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
        startButton = findViewById(R.id.start_stop)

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
        handler.post(ticker)
    }

    override fun onPause() {
        handler.removeCallbacks(ticker)
        super.onPause()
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
