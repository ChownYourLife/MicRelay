package com.micrelay.app

import android.content.Context
import android.content.SharedPreferences
import java.security.SecureRandom

/** Small persistent settings: pairing code, device id and microphone mode. */
object Prefs {
    const val MODE_STANDARD = 0
    const val MODE_VOICE = 1
    const val MODE_RAW = 2

    private const val FILE = "micrelay"
    private const val KEY_CODE = "code"
    private const val KEY_DEVICE_ID = "device_id"
    private const val KEY_MODE = "mode"
    private const val KEY_KEEP_AWAKE = "keep_awake"

    private val random = SecureRandom()

    private fun prefs(c: Context): SharedPreferences =
        c.applicationContext.getSharedPreferences(FILE, Context.MODE_PRIVATE)

    /** The 6-digit code a PC must send to connect. Created on first use. */
    @Synchronized
    fun code(c: Context): Int {
        val p = prefs(c)
        var code = p.getInt(KEY_CODE, 0)
        if (code == 0) {
            code = newCode()
            p.edit().putInt(KEY_CODE, code).apply()
        }
        return code
    }

    @Synchronized
    fun regenerateCode(c: Context): Int {
        val code = newCode()
        prefs(c).edit().putInt(KEY_CODE, code).apply()
        return code
    }

    /** Random id that lets PCs recognise this phone even if its IP address changes. */
    @Synchronized
    fun deviceId(c: Context): Int {
        val p = prefs(c)
        var id = p.getInt(KEY_DEVICE_ID, 0)
        while (id == 0) {
            id = random.nextInt()
            p.edit().putInt(KEY_DEVICE_ID, id).apply()
        }
        return id
    }

    /** Keep the screen on (dark) while running: Android throttles Wi-Fi when it's off. */
    fun keepAwake(c: Context): Boolean = prefs(c).getBoolean(KEY_KEEP_AWAKE, true)

    fun setKeepAwake(c: Context, on: Boolean) {
        prefs(c).edit().putBoolean(KEY_KEEP_AWAKE, on).apply()
    }

    fun mode(c: Context): Int = prefs(c).getInt(KEY_MODE, MODE_STANDARD).coerceIn(MODE_STANDARD, MODE_RAW)

    fun setMode(c: Context, mode: Int) {
        prefs(c).edit().putInt(KEY_MODE, mode).apply()
    }

    fun formatCode(code: Int): String {
        val s = code.toString().padStart(6, '0')
        return s.substring(0, 3) + " " + s.substring(3)
    }

    private fun newCode(): Int = 100000 + random.nextInt(900000)
}
