package com.sangam.phoneagent.llm

/** Thin JNI surface over llama.cpp (app/src/main/cpp/llama_jni.cpp). */
object LlamaNative {
    init {
        System.loadLibrary("phoneagent_llama")
    }

    fun interface ByteSink {
        /** Complete UTF-8 text from the model. Return false to stop generating. */
        fun onBytes(bytes: ByteArray): Boolean
    }

    external fun systemInfo(): String
    external fun load(path: String, nCtx: Int, nThreads: Int): Long
    external fun free(handle: Long)
    external fun reset(handle: Long)

    /** Returns [prompt tokens, evaluated, prompt us, generated, generation us, first token us]. */
    external fun generate(handle: Long, prompt: String, maxTokens: Int, temperature: Float, sink: ByteSink): LongArray?
}
