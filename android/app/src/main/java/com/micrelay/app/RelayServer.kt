package com.micrelay.app

import java.io.IOException
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetSocketAddress
import java.net.SocketTimeoutException
import java.nio.ByteBuffer

/**
 * Network side of the phone app (the "server").
 *
 * Plain JVM code with no Android imports, so it can be tested on a desktop JVM.
 * One UDP socket handles everything:
 *  - DISCOVER from a PC  -> reply ANNOUNCE (name, id, sample rate)
 *  - HELLO with the right pairing code -> that PC becomes a client, reply WELCOME
 *  - HELLO keepalives every second keep a client alive; silence for 4 s drops it
 *  - the capture thread calls [sendAudio] every 10 ms to stream to all clients
 *    (up to [MAX_CLIENTS] PCs at once)
 *
 * See README.md ("Protocol") for the packet layouts. Integers are big-endian,
 * audio is 16-bit little-endian PCM, mono.
 */
class RelayServer(
    private val port: Int,
    private val deviceId: Int,
    private val deviceName: String,
    private val pairingCode: () -> Int,
    private val listener: Listener,
) {
    fun interface Listener {
        fun onClientsChanged(clients: List<ClientInfo>)
    }

    class ClientInfo(val address: InetSocketAddress, val session: Int, val name: String) {
        @Volatile
        var lastSeenMs: Long = 0L
        val description: String
            get() = "$name (${address.address?.hostAddress ?: address.hostString})"
    }

    /** Connected PCs. Replaced (never mutated) by the network thread, read by the capture thread. */
    @Volatile
    var clients: List<ClientInfo> = emptyList()
        private set

    /** Current capture format and state, reported to PCs. Set by the capture thread. */
    @Volatile
    var sampleRate: Int = 48000

    @Volatile
    var muted: Boolean = false

    @Volatile
    var micError: Boolean = false

    @Volatile
    private var running = false
    private var socket: DatagramSocket? = null
    private var thread: Thread? = null
    private var lastRejectMs = 0L

    // Only touched by the capture thread.
    private var seq = 0
    private val audioPacket = ByteArray(AUDIO_HEADER + MAX_FRAME_BYTES)
    private val audioDatagram = DatagramPacket(audioPacket, audioPacket.size)

    /** Binds the UDP port and starts answering. Throws IOException if the port is taken. */
    @Throws(IOException::class)
    fun start() {
        val s = DatagramSocket(null)
        try {
            s.reuseAddress = true
            s.broadcast = true
            s.soTimeout = RECEIVE_TIMEOUT_MS
            s.bind(InetSocketAddress(port))
        } catch (e: IOException) {
            s.close()
            throw e
        }
        socket = s
        running = true
        thread = Thread({ receiveLoop(s) }, "MicRelay-net").also {
            it.isDaemon = true
            it.start()
        }
    }

    /** Closes the socket and waits for the network thread. Safe to call on any thread. */
    fun stop() {
        running = false
        socket?.close()
        try {
            thread?.join(1000)
        } catch (e: InterruptedException) {
            Thread.currentThread().interrupt()
        }
        thread = null
        socket = null
        if (clients.isNotEmpty()) setClients(emptyList())
    }

    /** Tells the connected PCs that we're going away. Call from a background thread. */
    fun sayGoodbye() {
        val s = socket ?: return
        for (c in clients) {
            val bye = message(T_BYE, 4) { it.putInt(c.session) }
            send(s, bye, c.address)
            send(s, bye, c.address)
        }
    }

    /**
     * Sends one frame of audio (normally 10 ms) to every connected PC.
     * [pcm] holds 16-bit little-endian mono samples. Called by the capture thread only.
     */
    fun sendAudio(pcm: ByteArray, offset: Int, length: Int, rate: Int, isMuted: Boolean): Boolean {
        val n = seq
        seq = n + 1 // the sequence keeps counting even when nobody listens
        val targets = clients
        val s = socket
        if (targets.isEmpty() || s == null || length <= 0 || length > MAX_FRAME_BYTES) return false
        val bb = ByteBuffer.wrap(audioPacket)
        bb.put(MAGIC_0).put(MAGIC_1).put(VERSION).put(T_AUDIO.toByte())
        bb.putInt(0).putInt(n).putInt(rate) // session is filled in per PC below
        bb.put((if (isMuted) FLAG_MUTED else 0).toByte()).put(1.toByte())
        if (isMuted) {
            audioPacket.fill(0, AUDIO_HEADER, AUDIO_HEADER + length)
        } else {
            System.arraycopy(pcm, offset, audioPacket, AUDIO_HEADER, length)
        }
        audioDatagram.setData(audioPacket, 0, AUDIO_HEADER + length)
        var sent = false
        for (c in targets) {
            bb.putInt(4, c.session)
            audioDatagram.socketAddress = c.address
            try {
                s.send(audioDatagram)
                sent = true
            } catch (e: IOException) {
                // Wi-Fi hiccup: drop this frame, keep going
            }
        }
        return sent
    }

    // ---------------------------------------------------------------------------------

    private fun receiveLoop(s: DatagramSocket) {
        val buf = ByteArray(2048)
        val packet = DatagramPacket(buf, buf.size)
        while (running) {
            packet.setData(buf, 0, buf.size)
            try {
                s.receive(packet)
                handle(s, packet)
            } catch (e: SocketTimeoutException) {
                // nothing received; fall through to the timeout check
            } catch (e: IOException) {
                if (!running) break
                sleepQuietly(50)
            } catch (e: RuntimeException) {
                // malformed packet; ignore it
            }
            expireClients()
        }
    }

    private fun handle(s: DatagramSocket, p: DatagramPacket) {
        val d = p.data
        val o = p.offset
        val len = p.length
        if (len < 4 || d[o] != MAGIC_0 || d[o + 1] != MAGIC_1 || d[o + 2] != VERSION) return
        val from = p.socketAddress as? InetSocketAddress ?: return
        val bb = ByteBuffer.wrap(d, o + 4, len - 4)
        when (d[o + 3].toInt()) {
            T_DISCOVER -> send(s, announce(), from)
            T_HELLO -> {
                val session = bb.int
                val code = bb.int
                onHello(s, from, session, code, readName(bb))
            }
            T_BYE -> {
                val session = bb.int
                val list = clients
                val gone = list.filter { it.session == session && it.address == from }
                if (gone.isNotEmpty()) setClients(list - gone.toSet())
            }
        }
    }

    private fun onHello(s: DatagramSocket, from: InetSocketAddress, session: Int, code: Int, name: String) {
        val now = nowMs()
        val list = clients
        val existing = list.firstOrNull { it.session == session && it.address == from }
        if (code != pairingCode()) {
            // The code was changed on the phone: drop this PC right away.
            if (existing != null) setClients(list - existing)
            // Answer wrong codes at most once a second, which makes guessing impractical.
            if (now - lastRejectMs < REJECT_INTERVAL_MS) return
            lastRejectMs = now
            send(s, message(T_REJECT, 5) { it.putInt(session).put(REJECT_BAD_CODE.toByte()) }, from)
            return
        }
        if (existing != null) {
            existing.lastSeenMs = now
        } else {
            // A PC that vanished without saying goodbye simply times out after 4 s.
            if (list.size >= MAX_CLIENTS) {
                send(s, message(T_REJECT, 5) { it.putInt(session).put(REJECT_BUSY.toByte()) }, from)
                return
            }
            val fresh = ClientInfo(from, session, name.ifBlank { from.address?.hostAddress ?: "PC" })
            fresh.lastSeenMs = now
            setClients(list + fresh)
        }
        val flags = (if (muted) FLAG_MUTED else 0) or (if (micError) FLAG_MIC_ERROR else 0)
        val nameBytes = encodeName(deviceName)
        send(s, message(T_WELCOME, 13 + 1 + nameBytes.size) {
            it.putInt(session).putInt(deviceId).putInt(sampleRate).put(flags.toByte())
            it.put(nameBytes.size.toByte()).put(nameBytes)
        }, from)
    }

    private fun announce(): ByteArray {
        val nameBytes = encodeName(deviceName)
        val flags = if (clients.isNotEmpty()) FLAG_BUSY else 0
        return message(T_ANNOUNCE, 11 + 1 + nameBytes.size) {
            it.putInt(deviceId).putInt(sampleRate).putShort(port.toShort()).put(flags.toByte())
            it.put(nameBytes.size.toByte()).put(nameBytes)
        }
    }

    private fun expireClients() {
        val list = clients
        if (list.isEmpty()) return
        val now = nowMs()
        val alive = list.filter { now - it.lastSeenMs <= CLIENT_TIMEOUT_MS }
        if (alive.size != list.size) setClients(alive)
    }

    private fun setClients(list: List<ClientInfo>) {
        clients = list
        try {
            listener.onClientsChanged(list)
        } catch (e: RuntimeException) {
            // never let UI code break the network thread
        }
    }

    private fun send(s: DatagramSocket, data: ByteArray, to: InetSocketAddress) {
        try {
            s.send(DatagramPacket(data, data.size, to))
        } catch (e: IOException) {
            // unreachable network etc.; the PC will retry
        }
    }

    companion object {
        const val DEFAULT_PORT = 50505

        const val MAGIC_0: Byte = 0x4D // 'M'
        const val MAGIC_1: Byte = 0x52 // 'R'
        const val VERSION: Byte = 1

        const val T_DISCOVER = 1
        const val T_ANNOUNCE = 2
        const val T_HELLO = 3
        const val T_WELCOME = 4
        const val T_REJECT = 5
        const val T_BYE = 6
        const val T_AUDIO = 16

        const val REJECT_BAD_CODE = 1
        const val REJECT_BUSY = 2
        const val MAX_CLIENTS = 4
        const val FLAG_MUTED = 0x01
        const val FLAG_MIC_ERROR = 0x02
        const val FLAG_BUSY = 0x01

        const val AUDIO_HEADER = 18
        const val MAX_FRAME_BYTES = 960 // 10 ms of 48 kHz mono 16-bit
        const val MAX_NAME_BYTES = 64

        const val CLIENT_TIMEOUT_MS = 4000L
        const val REJECT_INTERVAL_MS = 1000L
        private const val RECEIVE_TIMEOUT_MS = 250

        private fun nowMs(): Long = System.nanoTime() / 1_000_000L

        private inline fun message(type: Int, bodySize: Int, body: (ByteBuffer) -> Unit): ByteArray {
            val bb = ByteBuffer.allocate(4 + bodySize)
            bb.put(MAGIC_0).put(MAGIC_1).put(VERSION).put(type.toByte())
            body(bb)
            return bb.array()
        }

        fun encodeName(name: String): ByteArray {
            val raw = name.toByteArray(Charsets.UTF_8)
            if (raw.size <= MAX_NAME_BYTES) return raw
            var cut = MAX_NAME_BYTES
            // don't split a multi-byte UTF-8 character
            while (cut > 0 && (raw[cut].toInt() and 0xC0) == 0x80) cut--
            return raw.copyOf(cut)
        }

        private fun readName(bb: ByteBuffer): String {
            if (!bb.hasRemaining()) return ""
            val n = bb.get().toInt() and 0xFF
            if (n == 0 || bb.remaining() < n) return ""
            val b = ByteArray(n)
            bb.get(b)
            return String(b, Charsets.UTF_8)
        }

        private fun sleepQuietly(ms: Long) {
            try {
                Thread.sleep(ms)
            } catch (e: InterruptedException) {
                Thread.currentThread().interrupt()
            }
        }
    }
}
