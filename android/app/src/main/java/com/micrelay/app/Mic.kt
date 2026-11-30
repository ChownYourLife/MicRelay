package com.micrelay.app

import android.annotation.SuppressLint
import android.content.Context
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioRecord
import android.media.MediaRecorder
import android.media.audiofx.AcousticEchoCanceler
import android.media.audiofx.AudioEffect
import android.media.audiofx.AutomaticGainControl
import android.media.audiofx.NoiseSuppressor
import android.os.Build

/** The phone microphone: 16-bit mono PCM, read in 10 ms frames. */
class Mic private constructor(
    private val record: AudioRecord,
    val sampleRate: Int,
    val sourceName: String,
) {
    private val effects = ArrayList<AudioEffect>()

    val frameBytes: Int get() = sampleRate / 100 * 2

    /** Blocks until [len] bytes are read. Returns false if the recorder failed. */
    fun readFully(buf: ByteArray, len: Int): Boolean {
        var off = 0
        while (off < len) {
            val n = record.read(buf, off, len - off)
            if (n <= 0) return false
            off += n
        }
        return true
    }

    fun release() {
        for (e in effects) {
            try {
                e.release()
            } catch (ex: RuntimeException) {
            }
        }
        effects.clear()
        try {
            record.stop()
        } catch (e: IllegalStateException) {
        }
        record.release()
    }

    private fun enableVoiceEffects() {
        val id = record.audioSessionId
        try {
            if (NoiseSuppressor.isAvailable()) NoiseSuppressor.create(id)?.let { it.setEnabled(true); effects.add(it) }
        } catch (e: RuntimeException) {
        }
        try {
            if (AcousticEchoCanceler.isAvailable()) AcousticEchoCanceler.create(id)?.let { it.setEnabled(true); effects.add(it) }
        } catch (e: RuntimeException) {
        }
        try {
            if (AutomaticGainControl.isAvailable()) AutomaticGainControl.create(id)?.let { it.setEnabled(true); effects.add(it) }
        } catch (e: RuntimeException) {
        }
    }

    companion object {
        private val RATES = intArrayOf(48000, 44100, 16000)

        /** Opens the microphone for [mode] (see [Prefs]), trying fallbacks. Null if nothing works. */
        @SuppressLint("MissingPermission") // the service only runs after RECORD_AUDIO was granted
        fun open(context: Context, mode: Int): Mic? {
            for ((source, label) in sourcesFor(context, mode)) {
                for (rate in RATES) {
                    val min = AudioRecord.getMinBufferSize(rate, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
                    if (min <= 0) continue
                    val size = maxOf(min * 2, rate / 100 * 2 * 8)
                    val record = try {
                        AudioRecord(source, rate, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT, size)
                    } catch (e: Exception) {
                        null
                    } ?: continue
                    if (record.state != AudioRecord.STATE_INITIALIZED) {
                        record.release()
                        continue
                    }
                    try {
                        record.startRecording()
                    } catch (e: Exception) {
                        record.release()
                        continue
                    }
                    if (record.recordingState != AudioRecord.RECORDSTATE_RECORDING) {
                        record.release()
                        continue
                    }
                    val mic = Mic(record, rate, label)
                    if (mode == Prefs.MODE_VOICE) mic.enableVoiceEffects()
                    return mic
                }
            }
            return null
        }

        private fun sourcesFor(context: Context, mode: Int): List<Pair<Int, String>> = when (mode) {
            Prefs.MODE_VOICE -> listOf(
                MediaRecorder.AudioSource.VOICE_COMMUNICATION to "Voice (noise & echo reduction)",
                MediaRecorder.AudioSource.MIC to "Standard",
            )
            Prefs.MODE_RAW -> buildList {
                if (Build.VERSION.SDK_INT >= 24 && unprocessedSupported(context)) {
                    add(MediaRecorder.AudioSource.UNPROCESSED to "Raw (unprocessed)")
                }
                add(MediaRecorder.AudioSource.VOICE_RECOGNITION to "Raw (minimal processing)")
                add(MediaRecorder.AudioSource.MIC to "Standard")
            }
            else -> listOf(MediaRecorder.AudioSource.MIC to "Standard")
        }

        private fun unprocessedSupported(context: Context): Boolean {
            if (Build.VERSION.SDK_INT < 24) return false
            val am = context.getSystemService(Context.AUDIO_SERVICE) as AudioManager
            return am.getProperty(AudioManager.PROPERTY_SUPPORT_AUDIO_SOURCE_UNPROCESSED) == "true"
        }
    }
}
