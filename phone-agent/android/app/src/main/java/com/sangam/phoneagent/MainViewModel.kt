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
import android.net.Uri
import com.sangam.phoneagent.speech.Mic
import com.sangam.phoneagent.speech.OwnerVoice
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

    /** Per language: a line about the owner voice (loaded name, test result or problem). */
    val ownerVoiceStatus = MutableStateFlow<Map<Lang, String>>(emptyMap())

    private fun setOwnerStatus(lang: Lang, text: String) { ownerVoiceStatus.value = ownerVoiceStatus.value + (lang to text) }

    private fun loadOwnerVoice(lang: Lang) {
        try {
            val v = OwnerVoice.load(ctx, lang)
            voice.setOwnerVoice(lang, v)
            setOwnerStatus(lang, if (v == null) "None. The phone's own voice is used." else "Using ${v.name} (${v.config.sampleRate} Hz)")
        } catch (e: Exception) {
            voice.setOwnerVoice(lang, null)
            setOwnerStatus(lang, "Could not load: ${e.message}")
        }
    }

    /** Copies a picked .onnx and .onnx.json into the app and switches the business to that voice. */
    fun importOwnerVoice(lang: Lang, uris: List<Uri>) {
        viewModelScope.launch(Dispatchers.IO) {
            try {
                val names = uris.associateWith { u -> queryName(u) }
                val model = names.entries.firstOrNull { it.value.endsWith(".onnx") }?.key ?: error("Pick the .onnx file and its .onnx.json together")
                val cfg = names.entries.firstOrNull { it.value.endsWith(".json") }?.key ?: error("Pick the .onnx.json file too")
                val dir = OwnerVoice.dir(ctx, lang).apply { mkdirs() }
                val tmpModel = File(dir, "voice.onnx.part")
                val tmpCfg = File(dir, "voice.onnx.json.part")
                ctx.contentResolver.openInputStream(model)!!.use { i -> tmpModel.outputStream().use { i.copyTo(it) } }
                ctx.contentResolver.openInputStream(cfg)!!.use { i -> tmpCfg.outputStream().use { i.copyTo(it) } }
                val voiceLang = com.sangam.phoneagent.core.PiperConfig.parse(tmpCfg.readText()).espeakVoice
                check(voiceLang == lang.code) { "That voice is for '$voiceLang', not ${lang.englishName}" }
                voice.setOwnerVoice(lang, null)
                tmpModel.renameTo(File(dir, "voice.onnx"))
                tmpCfg.renameTo(File(dir, "voice.onnx.json"))
                File(dir, "name.txt").writeText(names[model]!!.removeSuffix(".onnx"))
                loadOwnerVoice(lang)
            } catch (e: Exception) {
                setOwnerStatus(lang, "Import failed: ${e.message}")
            }
        }
    }

    fun removeOwnerVoice(lang: Lang) {
        voice.setOwnerVoice(lang, null)
        OwnerVoice.dir(ctx, lang).deleteRecursively()
        loadOwnerVoice(lang)
    }

    /** Speaks the greeting in the owner voice and reports how fast it was made. */
    fun testOwnerVoice(lang: Lang) {
        val v = voice.ownerVoice(lang) ?: return
        viewModelScope.launch(Dispatchers.Default) {
            try {
                v.synthesize(if (lang == Lang.TELUGU) "నమస్కారం" else "नमस्ते") // warm-up: the first run allocates
                val r = v.synthesize(business().greeting(lang))
                setOwnerStatus(lang, String.format(Locale.US, "Using %s. Made %.1f s of speech in %.2f s (%.2fx real time, lower is faster)", v.name, r.audioSeconds, r.synthMs / 1000.0, r.rtf))
                Player().play(r.samples, r.sampleRate)
            } catch (e: Exception) {
                setOwnerStatus(lang, "Test failed: ${e.message}")
            }
        }
    }

    private fun queryName(u: Uri): String =
        ctx.contentResolver.query(u, arrayOf(android.provider.OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c ->
            if (c.moveToFirst()) c.getString(0) else null
        } ?: u.lastPathSegment ?: ""

    val callBox = CallBox(app, viewModelScope, agent) { CallBox.Settings(lang.value, business(), autoAnswer.value) }

    init {
        viewModelScope.launch { ttsReady.value = try { voice.start() } catch (e: Exception) { false } }
        viewModelScope.launch(Dispatchers.IO) { Lang.entries.forEach { loadOwnerVoice(it) } }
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
