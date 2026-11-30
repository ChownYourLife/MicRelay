package com.micrelay.app

/** Live state shared between the background service and the screen (polled by the UI). */
object RelayState {
    @Volatile var running = false
    @Volatile var client: String? = null
    @Volatile var muted = false
    @Volatile var levelDb = -90f
    @Volatile var sampleRate = 0
    @Volatile var sourceName: String? = null
    @Volatile var error: String? = null
}
