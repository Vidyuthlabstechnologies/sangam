package com.sangam.phoneagent.speech

import ai.onnxruntime.OnnxTensor
import ai.onnxruntime.OrtEnvironment
import ai.onnxruntime.OrtSession
import android.content.Context
import com.sangam.phoneagent.core.Lang
import com.sangam.phoneagent.core.PiperConfig
import com.sangam.phoneagent.core.PiperText
import java.io.File
import java.nio.FloatBuffer
import java.nio.LongBuffer
import kotlin.math.abs

/** espeak-ng on the phone: Telugu and Hindi text to IPA phonemes, offline. */
object Espeak {
    init { System.loadLibrary("phoneagent_espeak") }

    @JvmStatic private external fun nativeInit(dataDir: String): Boolean
    @JvmStatic private external fun nativePhonemize(voice: String, text: String): String?

    @Volatile private var ready = false

    /** Copies the pronunciation data out of the app (about 1 MB) once, then starts espeak-ng. */
    @Synchronized
    fun start(ctx: Context) {
        if (ready) return
        val root = File(ctx.filesDir, "espeak")
        val data = File(root, "espeak-ng-data")
        val marker = File(root, ".v1")
        if (!marker.exists()) {
            data.deleteRecursively()
            fun copy(path: String) {
                val children = ctx.assets.list(path) ?: emptyArray()
                if (children.isEmpty()) {
                    val out = File(root, path).apply { parentFile?.mkdirs() }
                    ctx.assets.open(path).use { input -> out.outputStream().use { input.copyTo(it) } }
                } else children.forEach { copy("$path/$it") }
            }
            copy("espeak-ng-data")
            marker.writeText("1")
        }
        // espeak_Initialize takes the folder that contains espeak-ng-data.
        check(nativeInit(root.absolutePath)) { "espeak-ng did not start" }
        ready = true
    }

    fun clauses(voice: String, text: String): List<PiperText.Clause> {
        check(ready) { "espeak-ng not started" }
        val raw = nativePhonemize(voice, text) ?: error("espeak-ng has no voice '$voice'")
        return raw.split('\u001f').filter { it.isNotEmpty() }.map {
            val f = it.split('\u001d')
            PiperText.Clause(f[0], f[1].toInt(), f[2] == "1")
        }
    }
}

/**
 * The business owner's own voice: a small Piper (VITS) model trained once in
 * the cloud from the owner's consented recordings, then run here with no
 * internet. One file per language (.onnx plus its .onnx.json).
 */
class OwnerVoice(ctx: Context, model: File, configFile: File, threads: Int = 2, val name: String = model.nameWithoutExtension) : AutoCloseable {
    val config = PiperConfig.parse(configFile.readText())
    val lang: Lang = Lang.entries.firstOrNull { it.code == config.espeakVoice } ?: error("Owner voice is for '${config.espeakVoice}', not Telugu or Hindi")
    private val text = PiperText(config)
    private val env = OrtEnvironment.getEnvironment()
    private val session: OrtSession

    init {
        Espeak.start(ctx)
        val opts = OrtSession.SessionOptions().apply {
            setIntraOpNumThreads(threads)
            setOptimizationLevel(OrtSession.SessionOptions.OptLevel.ALL_OPT)
        }
        session = env.createSession(model.absolutePath, opts)
    }

    data class Result(val samples: ShortArray, val sampleRate: Int, val synthMs: Long, val audioSeconds: Double) {
        /** Seconds of compute per second of speech: under 1 is faster than real time. */
        val rtf get() = if (audioSeconds > 0) synthMs / 1000.0 / audioSeconds else 0.0
    }

    /** Text to speech, one sentence at a time, joined with a short pause. */
    fun synthesize(input: String): Result {
        val t0 = System.nanoTime()
        val sentences = text.sentences(Espeak.clauses(config.espeakVoice, input))
        val parts = ArrayList<FloatArray>()
        for (s in sentences) {
            val ids = text.ids(s)
            if (ids.size <= 3) continue
            parts.add(run(ids))
        }
        val gap = (config.sampleRate * 0.12).toInt()
        val total = parts.sumOf { it.size } + gap * maxOf(0, parts.size - 1)
        val out = ShortArray(total)
        var at = 0
        for ((i, p) in parts.withIndex()) {
            if (i > 0) at += gap
            // Piper normalises each sentence to full scale; keep a little headroom.
            val peak = p.maxOfOrNull { abs(it) }?.takeIf { it > 1e-8f } ?: 1f
            for (x in p) out[at++] = (x / peak * 0.9f * 32767f).toInt().coerceIn(-32768, 32767).toShort()
        }
        val ms = (System.nanoTime() - t0) / 1_000_000
        return Result(out, config.sampleRate, ms, total.toDouble() / config.sampleRate)
    }

    private fun run(ids: LongArray): FloatArray {
        val inputs = HashMap<String, OnnxTensor>()
        try {
            inputs["input"] = OnnxTensor.createTensor(env, LongBuffer.wrap(ids), longArrayOf(1, ids.size.toLong()))
            inputs["input_lengths"] = OnnxTensor.createTensor(env, LongBuffer.wrap(longArrayOf(ids.size.toLong())), longArrayOf(1))
            inputs["scales"] = OnnxTensor.createTensor(env, FloatBuffer.wrap(floatArrayOf(config.noiseScale, config.lengthScale, config.noiseW)), longArrayOf(3))
            if (config.numSpeakers > 1 && "sid" in session.inputNames) {
                inputs["sid"] = OnnxTensor.createTensor(env, LongBuffer.wrap(longArrayOf(config.speakerId.toLong())), longArrayOf(1))
            }
            session.run(inputs).use { r ->
                val t = r[0] as OnnxTensor
                val buf = t.floatBuffer
                return FloatArray(buf.remaining()).also { buf.get(it) }
            }
        } finally {
            inputs.values.forEach { it.close() }
        }
    }

    override fun close() = session.close()

    companion object {
        /** Where imported owner voices live: owner-voices/<lang>/voice.onnx + voice.onnx.json. */
        fun dir(ctx: Context, lang: Lang) = File(ctx.filesDir, "owner-voices/${lang.code}")

        fun load(ctx: Context, lang: Lang, threads: Int = 2): OwnerVoice? {
            val d = dir(ctx, lang)
            val model = File(d, "voice.onnx")
            val cfg = File(d, "voice.onnx.json")
            val name = File(d, "name.txt").takeIf { it.exists() }?.readText()?.trim() ?: "owner"
            return if (model.exists() && cfg.exists()) OwnerVoice(ctx, model, cfg, threads, name) else null
        }
    }
}
