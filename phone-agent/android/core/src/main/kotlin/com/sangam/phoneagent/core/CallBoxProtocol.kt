package com.sangam.phoneagent.core

import java.io.ByteArrayOutputStream

/**
 * Serial protocol spoken with the call box firmware (phone-agent/callbox-firmware,
 * described in phone-agent/docs/callbox-protocol.md).
 * Frame: A5 5A | type | length (2 bytes, little endian) | payload | XOR checksum.
 */
object CallBoxProtocol {
    const val HELLO = 0x01
    const val EVENT = 0x02
    const val LOG = 0x03
    const val AUDIO_UP = 0x10
    const val COMMAND = 0x20
    const val AUDIO_DOWN = 0x21
    const val MAX_PAYLOAD = 1024
    const val BAUD = 921600

    fun encode(type: Int, payload: ByteArray): ByteArray {
        require(payload.size <= MAX_PAYLOAD)
        val out = ByteArrayOutputStream(payload.size + 6)
        val lo = payload.size and 0xFF
        val hi = payload.size shr 8
        out.write(0xA5); out.write(0x5A); out.write(type); out.write(lo); out.write(hi)
        out.write(payload)
        var sum = type xor lo xor hi
        for (b in payload) sum = sum xor (b.toInt() and 0xFF)
        out.write(sum and 0xFF)
        return out.toByteArray()
    }

    fun command(text: String) = encode(COMMAND, text.toByteArray(Charsets.US_ASCII))

    data class Frame(val type: Int, val payload: ByteArray) {
        val text get() = String(payload, Charsets.UTF_8)
    }

    /** Streaming parser: feed raw serial bytes, get whole frames. Skips boot noise and bad checksums. */
    class Parser {
        private var state = 0
        private var type = 0
        private var len = 0
        private var got = 0
        private var sum = 0
        private var body = ByteArray(MAX_PAYLOAD)
        var badFrames = 0
            private set

        fun feed(data: ByteArray, n: Int = data.size): List<Frame> {
            val out = ArrayList<Frame>()
            for (i in 0 until n) {
                val b = data[i].toInt() and 0xFF
                when (state) {
                    0 -> if (b == 0xA5) state = 1
                    1 -> state = if (b == 0x5A) 2 else if (b == 0xA5) 1 else 0
                    2 -> { type = b; sum = b; state = 3 }
                    3 -> { len = b; sum = sum xor b; state = 4 }
                    4 -> {
                        len = len or (b shl 8); sum = sum xor b; got = 0
                        state = if (len > MAX_PAYLOAD) 0 else if (len == 0) 6 else 5
                    }
                    5 -> {
                        body[got++] = b.toByte(); sum = sum xor b
                        if (got == len) state = 6
                    }
                    6 -> {
                        if (b == sum) out.add(Frame(type, body.copyOf(len))) else badFrames++
                        state = 0
                    }
                }
            }
            return out
        }
    }

    /** Reads one field from the box's small flat JSON events without a JSON library. */
    fun field(json: String, key: String): String? {
        val m = Regex("\"" + Regex.escape(key) + "\"\\s*:\\s*(\"([^\"]*)\"|[-\\w.]+)").find(json) ?: return null
        return m.groups[2]?.value ?: m.groups[1]?.value
    }
}
