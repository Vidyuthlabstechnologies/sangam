package com.sangam.phoneagent

import android.app.Application
import android.content.Context
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.sangam.phoneagent.bench.Benchmark
import com.sangam.phoneagent.callbox.CallBox
import com.sangam.phoneagent.core.Business
import com.sangam.phoneagent.core.Lang
import com.sangam.phoneagent.core.Pcm
import com.sangam.phoneagent.core.SpeechDetector
import com.sangam.phoneagent.device.DeviceMonitor
import com.sangam.phoneagent.speech.Mic
import com.sangam.phoneagent.speech.Player
import com.sangam.phoneagent.speech.Voice
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

class MainViewModel(app: Application) : AndroidViewModel(app) {
    private val ctx: Context get() = getApplication()
    private val prefs = app.getSharedPreferences("phone-agent", Context.MODE_PRIVATE)

    val monitor = DeviceMonitor(app)
    val voice = Voice(app)
    val agent = Agent(app, voice, monitor)
    private val benchmark = Benchmark(agent, monitor)

    // ---- settings (kept between launches) ----
    val lang = MutableStateFlow(Lang.of(prefs.getString("lang", "te")!!))
    val llm = MutableStateFlow(ModelStore.Llm.valueOf(prefs.getString("llm", ModelStore.Llm.GEMMA4_E2B.name)!!))
    val threads = MutableStateFlow(prefs.getInt("threads", 4))
    val heatMinutes = MutableStateFlow(prefs.getInt("heat", 5))
    val autoAnswer = MutableStateFlow(prefs.getBoolean("autoAnswer", true))
    val businessName = MutableStateFlow(prefs.getString("bizName", Business().name)!!)
    val businessFacts = MutableStateFlow(prefs.getString("bizFacts", Business().facts)!!)

    fun business() = Business(name = businessName.value, facts = businessFacts.value)

    fun save() {
        prefs.edit()
            .putString("lang", lang.value.code).putString("llm", llm.value.name).putInt("threads", threads.value)
            .putInt("heat", heatMinutes.value).putBoolean("autoAnswer", autoAnswer.value)
            .putString("bizName", businessName.value).putString("bizFacts", businessFacts.value).apply()
    }

    // ---- live state for the screens ----
    val ttsReady = MutableStateFlow(false)
    val downloads = MutableStateFlow<Map<String, String>>(emptyMap())
    val readyTick = MutableStateFlow(0)
    val busy = MutableStateFlow<String?>(null)
    val reportText = MutableStateFlow<String?>(null)
    val reportFile = MutableStateFlow<File?>(null)
    val live = MutableStateFlow<DeviceMonitor.Sample?>(null)
    val talking = MutableStateFlow(false)
    val talkLog = MutableStateFlow<List<String>>(emptyList())

    val callBox = CallBox(app, viewModelScope, agent) { CallBox.Settings(lang.value, business(), autoAnswer.value) }

    init {
        viewModelScope.launch { ttsReady.value = try { voice.start() } catch (e: Exception) { false } }
        viewModelScope.launch(Dispatchers.Default) {
            while (isActive) { live.value = monitor.sample(); delay(2000) }
        }
    }

    fun isReady(item: ModelStore.Item) = ModelStore.isReady(ctx, item)

    fun download(item: ModelStore.Item) {
        if (downloads.value[item.id]?.endsWith("%") == true) return
        viewModelScope.launch(Dispatchers.IO) {
            try {
                ModelStore.download(ctx, item) { done, total ->
                    downloads.value = downloads.value + (item.id to "${done * 100 / maxOf(1, total)}%")
                }
                downloads.value = downloads.value - item.id
            } catch (e: Exception) {
                downloads.value = downloads.value + (item.id to "failed: ${e.message}. Tap again to resume.")
            }
            readyTick.value++
        }
    }

    private fun prepare(): String? {
        if (!ttsReady.value) return "Text-to-speech is not ready on this phone"
        if (!isReady(llm.value.item())) return "Download ${llm.value.title} first (Setup)"
        if (!isReady(ModelStore.asr(lang.value))) return "Download ${lang.value.englishName} speech recognition first (Setup)"
        return null
    }

    // ---- the phone test ----
    fun runBenchmark(langs: List<Lang>) {
        if (busy.value != null) return
        val missing = langs.firstOrNull { !isReady(ModelStore.asr(it)) }
        if (missing != null) { reportText.value = "Download ${missing.englishName} speech recognition first (Setup)"; return }
        if (!isReady(llm.value.item())) { reportText.value = "Download ${llm.value.title} first (Setup)"; return }
        save()
        viewModelScope.launch {
            busy.value = "Starting"
            val opts = Benchmark.Options(langs, llm.value, threads.value, heatMinutes.value, business())
            val r = benchmark.run(opts) { busy.value = it }
            val text = Benchmark.summary(r)
            reportText.value = text
            reportFile.value = withContext(Dispatchers.IO) {
                val dir = File(ctx.getExternalFilesDir(null), "reports").apply { mkdirs() }
                val stamp = SimpleDateFormat("yyyyMMdd-HHmm", Locale.US).format(Date())
                File(dir, "phone-agent-$stamp.txt").apply { writeText(text + "\n\n--- CSV ---\n" + Benchmark.csv(r)) }
            }
            busy.value = null
        }
    }

    // ---- talk to the agent on the loudspeaker ----
    private val mic = Mic()
    private var talkJob: Job? = null
    @Volatile private var agentBusy = false

    fun startTalk() {
        prepare()?.let { talkLog.value = listOf(it); return }
        save()
        talking.value = true
        talkLog.value = listOf("Loading models...")
        val detector = SpeechDetector()
        val player = Player()
        viewModelScope.launch(Dispatchers.Default) {
            try {
                agent.loadBrain(llm.value, threads.value).newCall()
                agent.loadAsr(lang.value)
                val g = voice.synthesize(business().greeting(lang.value), lang.value)
                agentBusy = true
                player.play(g.samples, g.sampleRate)
                agentBusy = false
                talkLog.value = listOf("Speak now in ${lang.value.englishName}. The agent answers after you pause.")
            } catch (e: Exception) {
                talkLog.value = listOf("Could not start: ${e.message}")
                talking.value = false
                return@launch
            }
            mic.start(viewModelScope) { samples ->
                if (agentBusy) return@start
                for (u in detector.push(samples)) {
                    agentBusy = true
                    talkJob = viewModelScope.launch(Dispatchers.Default) {
                        try {
                            val t = agent.turn(Pcm.shortsToFloats(u), lang.value, business()) { player.play(it.samples, it.sampleRate) }
                            talkLog.value = listOf(
                                "You: ${t.heard}",
                                "Agent: ${t.reply}",
                                "Answer started ${t.firstAudioMs} ms after you stopped (hearing ${t.asrMs} ms, thinking ${t.llmFirstSentenceMs} ms, voice ${t.ttsFirstMs} ms), ${"%.1f".format(t.tokensPerSecond)} tok/s",
                            ) + talkLog.value.take(30)
                        } catch (e: Exception) {
                            talkLog.value = listOf("Turn failed: ${e.message}") + talkLog.value
                        } finally {
                            detector.reset()
                            agentBusy = false
                        }
                    }
                    break
                }
            }
        }
    }

    fun stopTalk() {
        mic.stop()
        talkJob?.cancel()
        talking.value = false
        agentBusy = false
    }

    override fun onCleared() {
        stopTalk()
        callBox.disconnect()
        voice.stop()
        agent.release()
    }
}
