package com.sangam.phoneagent.core

import kotlin.math.PI
import kotlin.math.cos
import kotlin.math.ln
import kotlin.math.sin
import kotlin.math.sqrt

/**
 * Log-mel features for IndicConformer (NeMo style): 16 kHz, pre-emphasis 0.97,
 * 25 ms Hann window centred in a 512-point FFT, 10 ms hop, power spectrum,
 * 80 mel filters, natural log with a 2^-24 guard, then per-feature
 * normalisation over the utterance. Matches the Python reference that read
 * the repo's Telugu sample correctly.
 *
 * @param melFilters 257 rows (FFT bins) x 80 columns, from mel_filters.json
 * @param window 400 Hann weights, from hanning_window.json
 */
class Featurizer(private val melFilters: Array<FloatArray>, private val window: FloatArray) {
    val nMels = melFilters[0].size

    init {
        require(melFilters.size == N_FFT / 2 + 1) { "mel filter rows ${melFilters.size}, want ${N_FFT / 2 + 1}" }
        require(window.size == WIN) { "window ${window.size}, want $WIN" }
    }

    private val paddedWindow = FloatArray(N_FFT).also { w ->
        val off = (N_FFT - WIN) / 2
        for (i in 0 until WIN) w[off + i] = window[i]
    }
    private val fft = Fft(N_FFT)

    /** Returns features laid out [mel][frame], flattened row-major, and the frame count. */
    fun compute(pcm16k: FloatArray): Pair<FloatArray, Int> {
        val n = pcm16k.size
        val x = FloatArray(n)
        if (n > 0) x[0] = pcm16k[0]
        for (i in 1 until n) x[i] = pcm16k[i] - PREEMPH * pcm16k[i - 1]
        val pad = N_FFT / 2
        val padded = FloatArray(n + 2 * pad)
        System.arraycopy(x, 0, padded, pad, n)
        val frames = if (padded.size >= N_FFT) 1 + (padded.size - N_FFT) / HOP else 0
        val out = FloatArray(nMels * frames)
        val re = DoubleArray(N_FFT)
        val im = DoubleArray(N_FFT)
        val power = DoubleArray(N_FFT / 2 + 1)
        for (t in 0 until frames) {
            val start = t * HOP
            for (i in 0 until N_FFT) {
                re[i] = (padded[start + i] * paddedWindow[i]).toDouble()
                im[i] = 0.0
            }
            fft.transform(re, im)
            for (k in 0..N_FFT / 2) power[k] = re[k] * re[k] + im[k] * im[k]
            for (m in 0 until nMels) {
                var acc = 0.0
                for (k in 0..N_FFT / 2) {
                    val f = melFilters[k][m]
                    if (f != 0f) acc += power[k] * f
                }
                out[m * frames + t] = ln(acc + LOG_GUARD).toFloat()
            }
        }
        // Per-feature normalisation (sample standard deviation, like NeMo).
        if (frames > 1) {
            for (m in 0 until nMels) {
                var mean = 0.0
                for (t in 0 until frames) mean += out[m * frames + t]
                mean /= frames
                var v = 0.0
                for (t in 0 until frames) {
                    val d = out[m * frames + t] - mean
                    v += d * d
                }
                val sd = sqrt(v / (frames - 1)) + 1e-5
                for (t in 0 until frames) out[m * frames + t] = ((out[m * frames + t] - mean) / sd).toFloat()
            }
        }
        return out to frames
    }

    companion object {
        const val SAMPLE_RATE = 16000
        const val N_FFT = 512
        const val WIN = 400
        const val HOP = 160
        const val PREEMPH = 0.97f
        val LOG_GUARD = Math.pow(2.0, -24.0)

        /** Reads mel_filters.json / hanning_window.json: plain nested number arrays. */
        fun parseNumbers(json: String): FloatArray {
            val out = ArrayList<Float>(1 shl 15)
            val re = Regex("-?\\d+(?:\\.\\d+)?(?:[eE][-+]?\\d+)?")
            for (m in re.findAll(json)) out.add(m.value.toFloat())
            return out.toFloatArray()
        }

        fun fromJson(melJson: String, windowJson: String, nMels: Int = 80): Featurizer {
            val flat = parseNumbers(melJson)
            val rows = flat.size / nMels
            val mel = Array(rows) { r -> FloatArray(nMels) { c -> flat[r * nMels + c] } }
            return Featurizer(mel, parseNumbers(windowJson))
        }
    }
}

/** In-place iterative radix-2 complex FFT. */
internal class Fft(private val n: Int) {
    private val levels = Integer.numberOfTrailingZeros(n)
    private val cosT = DoubleArray(n / 2) { cos(2 * PI * it / n) }
    private val sinT = DoubleArray(n / 2) { sin(2 * PI * it / n) }

    init {
        require(n > 0 && n and (n - 1) == 0) { "FFT size must be a power of two" }
    }

    fun transform(re: DoubleArray, im: DoubleArray) {
        for (i in 0 until n) {
            val j = Integer.reverse(i) ushr (32 - levels)
            if (j > i) {
                var t = re[i]; re[i] = re[j]; re[j] = t
                t = im[i]; im[i] = im[j]; im[j] = t
            }
        }
        var size = 2
        while (size <= n) {
            val half = size / 2
            val step = n / size
            var i = 0
            while (i < n) {
                var k = 0
                for (j in i until i + half) {
                    val l = j + half
                    val tre = re[l] * cosT[k] + im[l] * sinT[k]
                    val tim = -re[l] * sinT[k] + im[l] * cosT[k]
                    re[l] = re[j] - tre
                    im[l] = im[j] - tim
                    re[j] += tre
                    im[j] += tim
                    k += step
                }
                i += size
            }
            size *= 2
        }
    }
}
