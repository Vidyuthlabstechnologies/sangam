package com.sangam.phoneagent

import android.content.Context
import com.sangam.phoneagent.core.Business
import com.sangam.phoneagent.core.IndicAsr
import com.sangam.phoneagent.core.Lang
import com.sangam.phoneagent.core.TextMetrics
import com.sangam.phoneagent.device.DeviceMonitor
import com.sangam.phoneagent.llm.Brain
import com.sangam.phoneagent.speech.Voice
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/**
 * The whole agent on the phone: hear (IndicConformer), think (Gemma via
 * llama.cpp), speak (the phone's text-to-speech). One turn = one thing the
 * caller said and the agent's spoken answer.
 */
class Agent(private val ctx: Context, val voice: Voice, private val monitor: DeviceMonitor) {
    private val asr = HashMap<Lang, IndicAsr>()
    var brain: Brain? = null
        private set
    var brainModel: ModelStore.Llm? = null
        private set
    var asrLoadMs = HashMap<Lang, Long>()
        private set

    @Synchronized
    fun loadAsr(lang: Lang): IndicAsr = asr.getOrPut(lang) {
        val item = ModelStore.asr(lang)
        check(ModelStore.isReady(ctx, item)) { "Download ${lang.englishName} speech recognition first" }
        val t0 = System.nanoTime()
        IndicAsr(ModelStore.dir(ctx, item), threads = 4).also { asrLoadMs[lang] = (System.nanoTime() - t0) / 1_000_000 }
    }

    @Synchronized
    fun loadBrain(llm: ModelStore.Llm, threads: Int): Brain {
        brain?.let { if (brainModel == llm) return it }
        brain?.close()
        brain = null
        check(ModelStore.isReady(ctx, llm.item())) { "Download ${llm.title} first" }
        return Brain(ModelStore.llmFile(ctx, llm), llm.format, threads).also { brain = it; brainModel = llm }
    }

    fun release() {
        asr.values.forEach { it.close() }
        asr.clear()
        brain?.close()
        brain = null
    }

    data class TurnStats(
        val lang: Lang,
        val heard: String,
        val reply: String,
        val audioSeconds: Double,
        val asrMs: Long,
        val llmFirstTokenMs: Long,
        val llmFirstSentenceMs: Long,
        val llmTotalMs: Long,
        val promptTokens: Int,
        val promptEvaluated: Int,
        val generatedTokens: Int,
        val tokensPerSecond: Double,
        val ttsFirstMs: Long,
        val firstAudioMs: Long,     // from end of the caller's speech to the first agent audio being ready
        val totalMs: Long,
        val inventedNumbers: List<String>,
        val memoryMb: Int,
        val batteryTempC: Double,
        val cpuTempC: Double?,
        val thermalStatus: Int,
        var expected: String? = null,
    ) {
        val cer get() = expected?.let { TextMetrics.cer(it, heard) }
    }

    /**
     * Runs one turn on 16 kHz audio. Each spoken sentence is handed to [speak]
     * in order as soon as it is ready; speaking overlaps with thinking.
     */
    suspend fun turn(
        pcm16k: FloatArray,
        lang: Lang,
        business: Business,
        speak: suspend (Voice.Speech) -> Unit,
    ): TurnStats = coroutineScope {
        val brain = brain ?: error("Load a thinking model first")
        val t0 = System.nanoTime()
        fun since() = (System.nanoTime() - t0) / 1_000_000
        val heard = withContext(Dispatchers.Default) { loadAsr(lang).transcribe(pcm16k) }
        val asrMs = since()
        val sentences = Channel<String>(Channel.UNLIMITED)
        var ttsFirstMs = 0L
        var firstAudioMs = 0L
        val speaker = launch {
            for (s in sentences) {
                val speech = voice.synthesize(s, lang)
                if (firstAudioMs == 0L) { firstAudioMs = since(); ttsFirstMs = speech.synthMs }
                speak(speech)
            }
        }
        val text = heard.text.ifBlank { "..." }
        val reply = withContext(Dispatchers.Default) {
            brain.reply(business, lang, text) { sentences.trySend(it) }
        }
        sentences.close()
        speaker.join()
        val m = monitor.sample()
        TurnStats(
            lang = lang, heard = heard.text, reply = reply.text, audioSeconds = heard.audioSeconds,
            asrMs = asrMs, llmFirstTokenMs = reply.firstTokenMs, llmFirstSentenceMs = reply.firstSentenceMs,
            llmTotalMs = reply.promptMs + reply.generationMs, promptTokens = reply.promptTokens,
            promptEvaluated = reply.promptEvaluated, generatedTokens = reply.generatedTokens,
            tokensPerSecond = reply.tokensPerSecond, ttsFirstMs = ttsFirstMs, firstAudioMs = firstAudioMs,
            totalMs = since(), inventedNumbers = TextMetrics.inventedNumbers(reply.text, business.facts),
            memoryMb = m.appMemoryMb, batteryTempC = m.batteryTempC, cpuTempC = m.cpuTempC, thermalStatus = m.thermalStatus,
        )
    }
}
