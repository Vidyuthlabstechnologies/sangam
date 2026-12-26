package com.sangam.phoneagent.llm

import com.sangam.phoneagent.core.Business
import com.sangam.phoneagent.core.Lang
import com.sangam.phoneagent.core.PromptFormat
import com.sangam.phoneagent.core.SentenceSplitter
import com.sangam.phoneagent.core.Turn
import java.io.File

/**
 * The thinking part of the agent, running fully on the phone. One instance per
 * loaded model; keeps the conversation of the current call.
 */
class Brain(val modelFile: File, val format: PromptFormat, threads: Int, nCtx: Int = 2048) : AutoCloseable {
    private val handle: Long
    val loadMs: Long
    private val history = ArrayList<Turn>()

    init {
        val t0 = System.nanoTime()
        handle = LlamaNative.load(modelFile.absolutePath, nCtx, threads)
        loadMs = (System.nanoTime() - t0) / 1_000_000
        check(handle != 0L) { "Could not load ${modelFile.name}. Is the download complete?" }
    }

    data class Reply(
        val text: String,
        val promptTokens: Int,
        val promptEvaluated: Int,
        val promptMs: Long,
        val generatedTokens: Int,
        val generationMs: Long,
        val firstTokenMs: Long,
        val firstSentenceMs: Long,
    ) {
        val tokensPerSecond get() = if (generationMs > 0) generatedTokens * 1000.0 / generationMs else 0.0
    }

    fun newCall() {
        history.clear()
        LlamaNative.reset(handle)
    }

    /**
     * Writes the reply to [userText]. Each finished sentence goes to [onSentence]
     * as soon as it is complete, so speech can start before the reply is done.
     */
    fun reply(business: Business, lang: Lang, userText: String, maxTokens: Int = 96, onSentence: (String) -> Unit): Reply {
        // Keep the prompt well inside the context: drop the oldest turns first.
        while (history.size > 6) history.removeAt(0)
        val prompt = format.build(business.systemPrompt(lang), history, userText)
        val splitter = SentenceSplitter()
        val raw = StringBuilder()
        val t0 = System.nanoTime()
        var firstSentenceMs = 0L
        var fed = 0
        val stats = LlamaNative.generate(handle, prompt, maxTokens, 0.3f) { bytes ->
            raw.append(String(bytes, Charsets.UTF_8))
            val visible = speakable(raw)
            if (visible.length > fed) {
                for (s in splitter.push(visible.substring(fed))) {
                    if (firstSentenceMs == 0L) firstSentenceMs = (System.nanoTime() - t0) / 1_000_000
                    onSentence(s)
                }
                fed = visible.length
            }
            true
        } ?: error("The model could not run this prompt (too long or out of memory).")
        splitter.flush()?.let {
            if (firstSentenceMs == 0L) firstSentenceMs = (System.nanoTime() - t0) / 1_000_000
            onSentence(it)
        }
        val text = format.clean(raw.toString())
        history.add(Turn(userText, text))
        return Reply(
            text = text,
            promptTokens = stats[0].toInt(),
            promptEvaluated = stats[1].toInt(),
            promptMs = stats[2] / 1000,
            generatedTokens = stats[3].toInt(),
            generationMs = stats[4] / 1000,
            firstTokenMs = stats[5] / 1000,
            firstSentenceMs = firstSentenceMs,
        )
    }

    override fun close() = LlamaNative.free(handle)

    companion object {
        private val markers = Regex("<\\|?[a-z_]+\\|?>|<[a-z_]+\\|>|[*#_`]")

        /**
         * The part of streamed text that may be spoken: skips a thought channel
         * (until it is closed) and drops turn markers or markdown. Not trimmed,
         * so spaces between streamed pieces survive.
         */
        fun speakable(raw: CharSequence): String {
            var s = raw.toString()
            if (s.trimStart().startsWith("<|channel>")) {
                val end = s.indexOf("<channel|>")
                if (end < 0) return ""
                s = s.substring(end + "<channel|>".length)
            }
            // Hold back a marker that is still arriving, e.g. "<tur".
            val open = s.lastIndexOf('<')
            if (open >= 0 && s.indexOf('>', open) < 0) s = s.substring(0, open)
            return s.replace(markers, "")
        }
    }
}
