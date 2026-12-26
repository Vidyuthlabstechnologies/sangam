package com.sangam.phoneagent.core

import java.nio.ByteBuffer
import java.nio.ByteOrder
import kotlin.math.max
import kotlin.math.min
import kotlin.math.sqrt

object Pcm {
    fun shortsToFloats(s: ShortArray, n: Int = s.size) = FloatArray(n) { s[it] / 32768f }

    fun floatsToShorts(f: FloatArray) = ShortArray(f.size) { (f[it].coerceIn(-1f, 1f) * 32767f).toInt().toShort() }

    fun bytesToShorts(b: ByteArray, off: Int = 0, len: Int = b.size): ShortArray {
        val out = ShortArray(len / 2)
        ByteBuffer.wrap(b, off, len).order(ByteOrder.LITTLE_ENDIAN).asShortBuffer().get(out)
        return out
    }

    fun shortsToBytes(s: ShortArray): ByteArray {
        val bb = ByteBuffer.allocate(s.size * 2).order(ByteOrder.LITTLE_ENDIAN)
        bb.asShortBuffer().put(s)
        return bb.array()
    }

    /**
     * Sample-rate conversion by windowed-sinc interpolation (good enough for
     * speech between 8, 16, 22.05 and 24 kHz). A low-pass at the lower Nyquist
     * avoids aliasing when going down.
     */
    fun resample(x: FloatArray, from: Int, to: Int): FloatArray {
        if (from == to || x.isEmpty()) return x.copyOf()
        val ratio = to.toDouble() / from
        val n = (x.size * ratio).toInt()
        val out = FloatArray(n)
        val cutoff = min(1.0, ratio) * 0.95
        val half = 12
        for (i in 0 until n) {
            val t = i / ratio
            val c = t.toInt()
            var acc = 0.0
            var wsum = 0.0
            for (k in c - half + 1..c + half) {
                if (k < 0 || k >= x.size) continue
                val d = t - k
                val w = sinc(d * cutoff) * cutoff * hann(d / half)
                acc += x[k] * w
                wsum += w
            }
            out[i] = if (wsum != 0.0) (acc / wsum).toFloat() else 0f
        }
        return out
    }

    private fun sinc(x: Double) = if (x == 0.0) 1.0 else Math.sin(Math.PI * x) / (Math.PI * x)

    private fun hann(x: Double) = if (x <= -1.0 || x >= 1.0) 0.0 else 0.5 * (1 + Math.cos(Math.PI * x))

    fun rms(x: ShortArray, off: Int = 0, len: Int = x.size): Double {
        var acc = 0.0
        for (i in off until off + len) acc += x[i].toDouble() * x[i]
        return sqrt(acc / max(1, len))
    }
}

/** Minimal WAV reader for the files Android's text-to-speech writes (PCM 16-bit). */
object Wav {
    data class Clip(val samples: ShortArray, val sampleRate: Int)

    fun read(bytes: ByteArray): Clip {
        val bb = ByteBuffer.wrap(bytes).order(ByteOrder.LITTLE_ENDIAN)
        require(bytes.size >= 12 && String(bytes, 0, 4) == "RIFF" && String(bytes, 8, 4) == "WAVE") { "not a WAV file" }
        var pos = 12
        var rate = 16000
        var channels = 1
        var bits = 16
        while (pos + 8 <= bytes.size) {
            val id = String(bytes, pos, 4)
            val size = bb.getInt(pos + 4)
            val body = pos + 8
            if (id == "fmt ") {
                channels = bb.getShort(body + 2).toInt()
                rate = bb.getInt(body + 4)
                bits = bb.getShort(body + 14).toInt()
            } else if (id == "data") {
                require(bits == 16) { "only 16-bit WAV is supported, got $bits" }
                val len = min(if (size < 0) bytes.size - body else size, bytes.size - body)
                val all = Pcm.bytesToShorts(bytes, body, len - len % 2)
                val mono = if (channels == 1) all else ShortArray(all.size / channels) { all[it * channels] }
                return Clip(mono, rate)
            }
            pos = body + size + (size and 1)
        }
        error("WAV has no data chunk")
    }

    fun write(samples: ShortArray, rate: Int): ByteArray {
        val data = Pcm.shortsToBytes(samples)
        val bb = ByteBuffer.allocate(44 + data.size).order(ByteOrder.LITTLE_ENDIAN)
        bb.put("RIFF".toByteArray()).putInt(36 + data.size).put("WAVE".toByteArray())
        bb.put("fmt ".toByteArray()).putInt(16).putShort(1).putShort(1).putInt(rate).putInt(rate * 2).putShort(2).putShort(16)
        bb.put("data".toByteArray()).putInt(data.size).put(data)
        return bb.array()
    }
}

/**
 * Energy-based end-of-speech detector for 20 ms frames. Tracks the noise
 * floor, starts an utterance after 3 loud frames (with 300 ms of lead-in kept)
 * and ends it after [silenceMs] of quiet. Phone-line audio is cleaner than a
 * room, so the same thresholds work for both.
 */
class SpeechDetector(
    private val sampleRate: Int = 16000,
    private val silenceMs: Int = 700,
    private val maxUtteranceMs: Int = 15000,
    private val minRms: Double = 250.0,
) {
    private val frame = sampleRate / 50
    private var floor = 300.0
    private var loudRun = 0
    private var quietRun = 0
    private var inSpeech = false
    private val lead = ArrayDeque<ShortArray>()
    private val current = ArrayList<ShortArray>()
    private var pending = ShortArray(0)

    val frameSamples get() = frame
    val speaking get() = inSpeech

    /** Feeds any number of samples; returns finished utterances (usually zero or one). */
    fun push(samples: ShortArray): List<ShortArray> {
        val all = if (pending.isEmpty()) samples else pending + samples
        val out = ArrayList<ShortArray>()
        var off = 0
        while (off + frame <= all.size) {
            val f = all.copyOfRange(off, off + frame)
            off += frame
            pushFrame(f)?.let { out.add(it) }
        }
        pending = all.copyOfRange(off, all.size)
        return out
    }

    fun reset() {
        inSpeech = false; loudRun = 0; quietRun = 0
        lead.clear(); current.clear(); pending = ShortArray(0)
    }

    private fun pushFrame(f: ShortArray): ShortArray? {
        val e = Pcm.rms(f)
        val loud = e > max(minRms, floor * 3.0)
        if (!inSpeech) {
            floor = if (e < floor) 0.9 * floor + 0.1 * e else 0.995 * floor + 0.005 * e
            lead.addLast(f)
            while (lead.size > 15) lead.removeFirst()
            loudRun = if (loud) loudRun + 1 else 0
            if (loudRun >= 3) {
                inSpeech = true
                quietRun = 0
                current.clear()
                current.addAll(lead)
                lead.clear()
            }
            return null
        }
        current.add(f)
        quietRun = if (loud) 0 else quietRun + 1
        val ms = current.size * 20
        if (quietRun * 20 >= silenceMs || ms >= maxUtteranceMs) {
            inSpeech = false
            loudRun = 0
            val keep = current.size - maxOf(0, quietRun - 10) // keep 200 ms of tail
            val total = ShortArray(keep * frame)
            for (i in 0 until keep) System.arraycopy(current[i], 0, total, i * frame, frame)
            current.clear()
            return total
        }
        return null
    }
}
