package com.sangam.phoneagent.bench

import com.sangam.phoneagent.Agent
import com.sangam.phoneagent.ModelStore
import com.sangam.phoneagent.core.Business
import com.sangam.phoneagent.core.Lang
import com.sangam.phoneagent.core.Pcm
import com.sangam.phoneagent.core.TestScript
import com.sangam.phoneagent.device.DeviceMonitor
import com.sangam.phoneagent.llm.LlamaNative
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.util.Locale

/**
 * The test the user runs on their phone. For each language it plays the part
 * of a caller (the phone's own voice speaks a fixed question), then times how
 * long the agent takes to hear, think and start answering. The heat test keeps
 * the agent busy for several minutes to show whether the phone slows down as
 * it warms up.
 */
class Benchmark(private val agent: Agent, private val monitor: DeviceMonitor) {
    data class Options(
        val langs: List<Lang>,
        val llm: ModelStore.Llm,
        val threads: Int,
        val heatMinutes: Int,
        val business: Business,
    )

    data class HeatPoint(val minute: Double, val tokensPerSecond: Double, val firstAudioMs: Long, val batteryTempC: Double, val cpuTempC: Double?, val thermalStatus: Int, val memoryMb: Int)

    data class Report(
        val phone: String,
        val options: Options,
        val cpuFeatures: String,
        val brainLoadMs: Long,
        val asrLoadMs: Map<Lang, Long>,
        val turns: List<Agent.TurnStats>,
        val heat: List<HeatPoint>,
        val start: DeviceMonitor.Sample,
        val peakMemoryMb: Int,
        val end: DeviceMonitor.Sample,
        val error: String? = null,
        /** Which voice the business spoke with, per language. */
        val voices: Map<Lang, String> = emptyMap(),
    )

    suspend fun run(opts: Options, progress: (String) -> Unit): Report = withContext(Dispatchers.Default) {
        val start = monitor.sample()
        var peak = start.appMemoryMb
        val turns = ArrayList<Agent.TurnStats>()
        val heat = ArrayList<HeatPoint>()
        var error: String? = null
        var brainLoadMs = 0L
        val sampler = CoroutineScope(Dispatchers.Default).launch {
            while (isActive) { peak = maxOf(peak, monitor.sample().appMemoryMb); delay(1000) }
        }
        try {
            progress("Loading ${opts.llm.title}")
            brainLoadMs = agent.loadBrain(opts.llm, opts.threads).loadMs
            for (lang in opts.langs) {
                progress("Loading ${lang.englishName} speech recognition")
                agent.loadAsr(lang)
                agent.brain!!.newCall()
                for ((i, q) in TestScript.questions.getValue(lang).withIndex()) {
                    progress("${lang.englishName} question ${i + 1} of ${TestScript.questions.getValue(lang).size}")
                    val pcm = callerAudio(q, lang)
                    val t = agent.turn(pcm, lang, opts.business) { /* timed, not played */ }
                    t.expected = q
                    turns.add(t)
                }
            }
            if (opts.heatMinutes > 0) {
                val lang = opts.langs.first()
                val qs = TestScript.questions.getValue(lang)
                val pcms = qs.map { callerAudio(it, lang) }
                val t0 = System.currentTimeMillis()
                var k = 0
                while (System.currentTimeMillis() - t0 < opts.heatMinutes * 60_000L) {
                    if (k % qs.size == 0) agent.brain!!.newCall()
                    val minute = (System.currentTimeMillis() - t0) / 60_000.0
                    progress(String.format(Locale.US, "Heat test: %.1f of %d minutes", minute, opts.heatMinutes))
                    val t = agent.turn(pcms[k % qs.size], lang, opts.business) {}
                    heat.add(HeatPoint(minute, t.tokensPerSecond, t.firstAudioMs, t.batteryTempC, t.cpuTempC, t.thermalStatus, t.memoryMb))
                    k++
                }
            }
        } catch (e: Throwable) {
            error = e.message ?: e.toString()
        } finally {
            sampler.cancel()
        }
        Report(
            phone = DeviceMonitor.phone(),
            options = opts,
            cpuFeatures = try { LlamaNative.systemInfo() } catch (e: Throwable) { "?" },
            brainLoadMs = brainLoadMs,
            asrLoadMs = HashMap(agent.asrLoadMs),
            turns = turns,
            heat = heat,
            start = start,
            peakMemoryMb = peak,
            end = monitor.sample(),
            error = error,
            voices = opts.langs.associateWith { l -> agent.voice.ownerVoice(l)?.let { "owner voice ${it.name}" } ?: "phone voice" },
        )
    }

    /** The caller's question as 16 kHz audio, spoken by the phone's own voice. */
    private suspend fun callerAudio(text: String, lang: Lang): FloatArray {
        val s = agent.voice.synthesize(text, lang, asBusiness = false)
        return Pcm.resample(Pcm.shortsToFloats(s.samples), s.sampleRate, 16000)
    }

    companion object {
        fun summary(r: Report): String = buildString {
            fun ms(v: Double) = String.format(Locale.US, "%.1f s", v / 1000)
            appendLine("Sangam phone agent test")
            appendLine("Phone: ${r.phone}")
            appendLine("Thinking model: ${r.options.llm.title}, ${r.options.threads} threads")
            r.error?.let { appendLine("STOPPED EARLY: $it") }
            appendLine("Model load: thinking ${ms(r.brainLoadMs.toDouble())}, " + r.asrLoadMs.entries.joinToString { "${it.key.englishName} hearing ${ms(it.value.toDouble())}" })
            appendLine("Memory: app ${r.peakMemoryMb} MB at peak; phone free RAM ${r.start.freeRamMb} -> ${r.end.freeRamMb} MB of ${r.start.totalRamMb} MB")
            appendLine("Heat: battery ${r.start.batteryTempC} -> ${r.end.batteryTempC} C" + (r.end.cpuTempC?.let { ", CPU $it C" } ?: "") +
                ", thermal state ${DeviceMonitor.thermalName(r.end.thermalStatus)}, battery ${r.start.batteryPct} -> ${r.end.batteryPct}%${if (r.end.charging) " (charging)" else ""}")
            for (lang in r.options.langs) {
                val ts = r.turns.filter { it.lang == lang }
                if (ts.isEmpty()) continue
                appendLine()
                appendLine("${lang.englishName} (business speaks in ${r.voices[lang] ?: "phone voice"}):")
                appendLine("  Reply starts after the caller stops: median ${ms(median(ts.map { it.firstAudioMs.toDouble() }))}, worst ${ms(ts.maxOf { it.firstAudioMs }.toDouble())} (plus ~0.7 s to notice the caller stopped)")
                appendLine("  Hearing ${ms(median(ts.map { it.asrMs.toDouble() }))}, thinking to first sentence ${ms(median(ts.map { it.llmFirstSentenceMs.toDouble() }))}, voice ${ms(median(ts.map { it.ttsFirstMs.toDouble() }))}")
                appendLine(String.format(Locale.US, "  Thinking speed %.1f words-pieces per second; hearing errors %.0f%% of letters", median(ts.map { it.tokensPerSecond }), 100 * median(ts.mapNotNull { it.cer })))
                for (t in ts) {
                    appendLine("  Q: ${t.expected}")
                    appendLine("     heard: ${t.heard}")
                    appendLine("     reply: ${t.reply}" + if (t.inventedNumbers.isNotEmpty()) "   [numbers not in facts: ${t.inventedNumbers.joinToString()}]" else "")
                }
            }
            if (r.heat.isNotEmpty()) {
                appendLine()
                appendLine("Heat test (${r.options.heatMinutes} min, ${r.heat.size} turns):")
                val first = r.heat.take(3)
                val last = r.heat.takeLast(3)
                appendLine(String.format(Locale.US, "  Start: %.1f tok/s, reply %s, battery %.1f C", first.map { it.tokensPerSecond }.average(), ms(first.map { it.firstAudioMs.toDouble() }.average()), first.first().batteryTempC))
                appendLine(String.format(Locale.US, "  End:   %.1f tok/s, reply %s, battery %.1f C, thermal %s", last.map { it.tokensPerSecond }.average(), ms(last.map { it.firstAudioMs.toDouble() }.average()), last.last().batteryTempC, DeviceMonitor.thermalName(last.last().thermalStatus)))
            }
        }

        fun csv(r: Report): String = buildString {
            appendLine("kind,lang,expected,heard,reply,audio_s,asr_ms,llm_first_token_ms,llm_first_sentence_ms,llm_total_ms,prompt_tokens,prompt_evaluated,generated_tokens,tokens_per_s,tts_first_ms,first_audio_ms,total_ms,cer,invented_numbers,memory_mb,battery_c,cpu_c,thermal")
            fun q(s: String?) = "\"" + (s ?: "").replace("\"", "'") + "\""
            for (t in r.turns) {
                appendLine(listOf("turn", t.lang.code, q(t.expected), q(t.heard), q(t.reply), "%.2f".format(Locale.US, t.audioSeconds), t.asrMs, t.llmFirstTokenMs, t.llmFirstSentenceMs, t.llmTotalMs, t.promptTokens, t.promptEvaluated, t.generatedTokens, "%.2f".format(Locale.US, t.tokensPerSecond), t.ttsFirstMs, t.firstAudioMs, t.totalMs, t.cer?.let { "%.3f".format(Locale.US, it) } ?: "", q(t.inventedNumbers.joinToString(" ")), t.memoryMb, t.batteryTempC, t.cpuTempC ?: "", t.thermalStatus).joinToString(","))
            }
            for (h in r.heat) {
                appendLine(listOf("heat", "", "", "", "", "%.2f".format(Locale.US, h.minute), "", "", "", "", "", "", "", "%.2f".format(Locale.US, h.tokensPerSecond), "", h.firstAudioMs, "", "", "", h.memoryMb, h.batteryTempC, h.cpuTempC ?: "", h.thermalStatus).joinToString(","))
            }
        }

        private fun median(v: List<Double>): Double = if (v.isEmpty()) 0.0 else v.sorted()[v.size / 2]
    }
}
