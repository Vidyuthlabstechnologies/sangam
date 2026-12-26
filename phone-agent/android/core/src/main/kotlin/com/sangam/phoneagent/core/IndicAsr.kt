package com.sangam.phoneagent.core

import ai.onnxruntime.OnnxTensor
import ai.onnxruntime.OrtEnvironment
import ai.onnxruntime.OrtSession
import java.io.File
import java.nio.FloatBuffer
import java.nio.LongBuffer

/**
 * Offline speech recognition for one language with an IndicConformer CTC pack
 * (model.int8.opt.onnx + .data, vocab.txt, mel_filters.json, hanning_window.json).
 * Runs on ONNX Runtime's CPU provider; nothing leaves the phone.
 */
class IndicAsr(dir: File, threads: Int = 4) : AutoCloseable {
    private val env = OrtEnvironment.getEnvironment()
    private val session: OrtSession
    private val featurizer = Featurizer.fromJson(
        File(dir, "mel_filters.json").readText(),
        File(dir, "hanning_window.json").readText(),
    )
    val vocab: List<String> = readVocab(File(dir, "vocab.txt"))

    init {
        val opts = OrtSession.SessionOptions().apply {
            setIntraOpNumThreads(threads)
            setOptimizationLevel(OrtSession.SessionOptions.OptLevel.ALL_OPT)
        }
        // The weights sit next to the graph as model.int8.opt.onnx.data and are memory-mapped.
        session = env.createSession(File(dir, "model.int8.opt.onnx").absolutePath, opts)
    }

    data class Result(val text: String, val featureMs: Long, val modelMs: Long, val audioSeconds: Double)

    fun transcribe(pcm16k: FloatArray): Result {
        val t0 = System.nanoTime()
        val (feats, frames) = featurizer.compute(pcm16k)
        val t1 = System.nanoTime()
        if (frames < 8) return Result("", (t1 - t0) / 1_000_000, 0, pcm16k.size / 16000.0)
        val text = OnnxTensor.createTensor(env, FloatBuffer.wrap(feats), longArrayOf(1, featurizer.nMels.toLong(), frames.toLong())).use { x ->
            OnnxTensor.createTensor(env, LongBuffer.wrap(longArrayOf(frames.toLong())), longArrayOf(1)).use { len ->
                session.run(mapOf("audio_signal" to x, "length" to len)).use { out ->
                    @Suppress("UNCHECKED_CAST")
                    val logprobs = (out[0].value as Array<Array<FloatArray>>)[0]
                    CtcDecoder.greedy(logprobs, vocab)
                }
            }
        }
        val t2 = System.nanoTime()
        return Result(text, (t1 - t0) / 1_000_000, (t2 - t1) / 1_000_000, pcm16k.size / 16000.0)
    }

    override fun close() {
        session.close()
    }

    companion object {
        fun readVocab(f: File): List<String> =
            f.readLines(Charsets.UTF_8).filter { it.isNotEmpty() }.map { line ->
                val i = line.lastIndexOf(' ')
                if (i > 0) line.substring(0, i) else line
            }
    }
}

object CtcDecoder {
    /** Greedy CTC: best token per frame, merge repeats, drop the blank (last vocabulary entry). */
    fun greedy(logprobs: Array<FloatArray>, vocab: List<String>): String {
        val blank = vocab.size - 1
        val sb = StringBuilder()
        var prev = -1
        for (row in logprobs) {
            var best = 0
            var bestV = Float.NEGATIVE_INFINITY
            for (k in row.indices) if (row[k] > bestV) { bestV = row[k]; best = k }
            if (best != prev && best != blank && best < vocab.size) {
                val piece = vocab[best]
                if (piece != "<unk>") sb.append(piece)
            }
            prev = best
        }
        return sb.toString().replace('\u2581', ' ').trim().replace(Regex("\\s+"), " ")
    }
}
