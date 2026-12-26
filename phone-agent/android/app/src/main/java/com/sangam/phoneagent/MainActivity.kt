package com.sangam.phoneagent

import android.Manifest
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Bundle
import android.speech.tts.TextToSpeech
import android.view.WindowManager
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.activity.viewModels
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.Checkbox
import androidx.compose.material3.FilterChip
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Switch
import androidx.compose.material3.Tab
import androidx.compose.material3.TabRow
import androidx.compose.material3.Text
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.ContextCompat
import androidx.core.content.FileProvider
import com.sangam.phoneagent.core.Lang
import com.sangam.phoneagent.device.DeviceMonitor

class MainActivity : ComponentActivity() {
    private val vm: MainViewModel by viewModels()
    private val askMic = registerForActivityResult(ActivityResultContracts.RequestPermission()) {}

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        // The tests and calls run in the foreground: keep the screen on while the app is open.
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            askMic.launch(Manifest.permission.RECORD_AUDIO)
        }
        setContent {
            MaterialTheme(colorScheme = lightColorScheme(primary = Color(0xFF1F5FBF))) {
                var tab by rememberSaveable { mutableIntStateOf(0) }
                Scaffold { pad ->
                    Column(Modifier.padding(pad).fillMaxSize()) {
                        Text("Sangam phone agent (test)", fontWeight = FontWeight.Bold, fontSize = 18.sp, modifier = Modifier.padding(16.dp, 12.dp, 16.dp, 4.dp))
                        TabRow(selectedTabIndex = tab) {
                            listOf("Setup", "Test", "Talk", "Call box").forEachIndexed { i, t ->
                                Tab(selected = tab == i, onClick = { tab = i; vm.save() }, text = { Text(t) })
                            }
                        }
                        Column(Modifier.verticalScroll(rememberScrollState()).padding(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                            LiveStrip(vm)
                            when (tab) {
                                0 -> SetupTab(vm, ::openTtsSettings)
                                1 -> TestTab(vm, ::share)
                                2 -> TalkTab(vm)
                                3 -> CallBoxTab(vm)
                            }
                        }
                    }
                }
            }
        }
    }

    private fun openTtsSettings() {
        try { startActivity(Intent("com.android.settings.TTS_SETTINGS")) } catch (e: Exception) {
            startActivity(Intent(TextToSpeech.Engine.ACTION_INSTALL_TTS_DATA))
        }
    }

    private fun share() {
        val text = vm.reportText.value ?: return
        getSystemService(ClipboardManager::class.java).setPrimaryClip(ClipData.newPlainText("phone agent test", text))
        val send = Intent(Intent.ACTION_SEND).apply {
            type = "text/plain"
            putExtra(Intent.EXTRA_TEXT, text)
            vm.reportFile.value?.let {
                putExtra(Intent.EXTRA_STREAM, FileProvider.getUriForFile(this@MainActivity, "$packageName.files", it))
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            }
        }
        startActivity(Intent.createChooser(send, "Send test results"))
    }
}

@Composable
private fun LiveStrip(vm: MainViewModel) {
    val s by vm.live.collectAsState()
    val v = s ?: return
    Text(
        "App memory ${v.appMemoryMb} MB, free RAM ${v.freeRamMb}/${v.totalRamMb} MB, battery ${v.batteryTempC} C ${v.batteryPct}%" +
            (v.cpuTempC?.let { ", CPU $it C" } ?: "") + ", heat: ${DeviceMonitor.thermalName(v.thermalStatus)}",
        fontSize = 12.sp, color = Color.DarkGray,
    )
}

@Composable
private fun Section(title: String, content: @Composable () -> Unit) {
    Card(Modifier.fillMaxWidth()) {
        Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(title, fontWeight = FontWeight.SemiBold)
            content()
        }
    }
}

@Composable
private fun LangPicker(vm: MainViewModel) {
    val lang by vm.lang.collectAsState()
    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        Lang.entries.forEach { l -> FilterChip(selected = lang == l, onClick = { vm.lang.value = l }, label = { Text("${l.englishName} ${l.nativeName}") }) }
    }
}

@Composable
private fun SetupTab(vm: MainViewModel, openTts: () -> Unit) {
    val dl by vm.downloads.collectAsState()
    val tick by vm.readyTick.collectAsState()
    val llm by vm.llm.collectAsState()
    val ttsReady by vm.ttsReady.collectAsState()
    Text("Everything runs on this phone. Download the models once (Wi-Fi recommended). No account or key is needed.", fontSize = 14.sp)
    Section("1. Hearing") {
        Lang.entries.forEach { l -> DownloadRow(vm, ModelStore.asr(l), dl, tick) }
    }
    Section("2. Thinking") {
        ModelStore.Llm.entries.forEach { m ->
            Row(verticalAlignment = Alignment.CenterVertically) {
                FilterChip(selected = llm == m, onClick = { vm.llm.value = m }, label = { Text(if (llm == m) "Using" else "Use") })
                Spacer(Modifier.padding(4.dp))
                Column(Modifier.fillMaxWidth()) { DownloadRow(vm, m.item(), dl, tick) }
            }
        }
        val threads by vm.threads.collectAsState()
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            Text("CPU threads", fontSize = 13.sp)
            listOf(2, 4, 6, 8).forEach { n -> FilterChip(selected = threads == n, onClick = { vm.threads.value = n }, label = { Text("$n") }) }
        }
    }
    Section("3. Speaking (the phone's own voice)") {
        if (!ttsReady) Text("Text-to-speech is starting or missing. Install Google Speech Services from the app store if this stays.", color = Color(0xFFB00020))
        else Lang.entries.forEach { l ->
            val st = vm.voice.status(l)
            Text("${l.englishName}: " + when {
                !st.available -> "not available. Open the voice settings and add ${l.englishName}."
                !st.offline -> "works only online now. Open the voice settings, Install voice data, download ${l.englishName}."
                else -> "installed for offline use (${st.voiceName})"
            }, fontSize = 13.sp)
        }
        OutlinedButton(onClick = openTts) { Text("Open voice settings") }
        Text("Engine: ${vm.voice.engineName}", fontSize = 12.sp, color = Color.Gray)
    }
    Section("3b. The owner's own voice (optional)") {
        val ownerStatus by vm.ownerVoiceStatus.collectAsState()
        Text("A voice trained once from the owner's recordings. Pick its .onnx and .onnx.json files together. It then answers every call in that language, offline.", fontSize = 13.sp)
        Lang.entries.forEach { l ->
            val picker = rememberLauncherForActivityResult(ActivityResultContracts.OpenMultipleDocuments()) { uris ->
                if (uris.isNotEmpty()) vm.importOwnerVoice(l, uris)
            }
            Text("${l.englishName}: ${ownerStatus[l] ?: "checking..."}", fontSize = 13.sp)
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedButton(onClick = { picker.launch(arrayOf("*/*")) }) { Text("Import") }
                if (vm.voice.ownerVoice(l) != null) {
                    OutlinedButton(onClick = { vm.testOwnerVoice(l) }) { Text("Test") }
                    OutlinedButton(onClick = { vm.removeOwnerVoice(l) }) { Text("Remove") }
                }
            }
        }
    }
    Section("4. The business the agent answers for") {
        val name by vm.businessName.collectAsState()
        val facts by vm.businessFacts.collectAsState()
        OutlinedTextField(name, { vm.businessName.value = it }, label = { Text("Business name") }, modifier = Modifier.fillMaxWidth())
        OutlinedTextField(facts, { vm.businessFacts.value = it }, label = { Text("Facts the agent may say") }, modifier = Modifier.fillMaxWidth(), minLines = 3)
    }
}

@Composable
private fun DownloadRow(vm: MainViewModel, item: ModelStore.Item, dl: Map<String, String>, tick: Int) {
    val ready = remember(tick, item.id) { vm.isReady(item) }
    val status = dl[item.id]
    Column {
        Text(item.title, fontSize = 13.sp)
        when {
            ready -> Text("Ready", color = Color(0xFF1B7F3B), fontSize = 13.sp)
            status != null && status.endsWith("%") -> {
                LinearProgressIndicator(progress = { status.removeSuffix("%").toFloat() / 100f }, modifier = Modifier.fillMaxWidth())
                Text("Downloading $status", fontSize = 12.sp)
            }
            else -> {
                if (status != null) Text(status, color = Color(0xFFB00020), fontSize = 12.sp)
                Button(onClick = { vm.download(item) }) { Text("Download ${"%.0f".format(item.totalBytes / 1e6)} MB") }
            }
        }
    }
}

@Composable
private fun TestTab(vm: MainViewModel, share: () -> Unit) {
    val busy by vm.busy.collectAsState()
    val report by vm.reportText.collectAsState()
    val heat by vm.heatMinutes.collectAsState()
    var te by remember { mutableStateOf(true) }
    var hi by remember { mutableStateOf(true) }
    Text("The phone plays a caller asking 5 fixed questions per language, then times how long the agent takes to hear, think and start answering. The heat test keeps it busy to see if the phone slows down when warm.", fontSize = 14.sp)
    Section("Run") {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Checkbox(te, { te = it }); Text("Telugu")
            Spacer(Modifier.padding(8.dp))
            Checkbox(hi, { hi = it }); Text("Hindi")
        }
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            Text("Heat test", fontSize = 13.sp)
            listOf(0, 5, 10, 20).forEach { m -> FilterChip(selected = heat == m, onClick = { vm.heatMinutes.value = m }, label = { Text(if (m == 0) "off" else "$m min") }) }
        }
        Text("Tip: unplug the charger and close other apps for a fair test.", fontSize = 12.sp, color = Color.Gray)
        if (busy != null) {
            LinearProgressIndicator(Modifier.fillMaxWidth())
            Text(busy!!)
        } else {
            Button(onClick = { vm.runBenchmark(listOfNotNull(Lang.TELUGU.takeIf { te }, Lang.HINDI.takeIf { hi })) }, enabled = te || hi) { Text("Start test") }
        }
    }
    report?.let {
        Section("Results") {
            Button(onClick = share) { Text("Send results") }
            Text(it, fontFamily = FontFamily.Monospace, fontSize = 11.sp)
        }
    }
}

@Composable
private fun TalkTab(vm: MainViewModel) {
    val talking by vm.talking.collectAsState()
    val log by vm.talkLog.collectAsState()
    Text("Talk to the agent on the loudspeaker, like a caller would. Everything is worked out on this phone; try it in flight mode.", fontSize = 14.sp)
    LangPicker(vm)
    if (!talking) Button(onClick = { vm.startTalk() }) { Text("Start talking") } else OutlinedButton(onClick = { vm.stopTalk() }) { Text("Stop") }
    log.forEach { Text(it, fontSize = 13.sp) }
}

@Composable
private fun CallBoxTab(vm: MainViewModel) {
    val st by vm.callBox.state.collectAsState()
    val auto by vm.autoAnswer.collectAsState()
    var number by rememberSaveable { mutableStateOf("") }
    var consent by rememberSaveable { mutableStateOf(false) }
    Text("With the ESP32 call box paired to this phone as a Bluetooth headset and plugged in by USB, the agent answers calls on this phone's own SIM number.", fontSize = 14.sp)
    Section("Box") {
        Text("USB: ${st.usb}", fontSize = 13.sp)
        Text("Box: ${if (st.boxFound) "found" else "not seen yet"}   Phone link: ${if (st.phoneLinked) "connected" else "not connected"}", fontSize = 13.sp)
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Button(onClick = { vm.callBox.connect() }) { Text("Connect box") }
            OutlinedButton(onClick = { vm.callBox.send("connect") }) { Text("Reconnect phone") }
        }
        if (!st.phoneLinked) Text("First time: phone Settings > Bluetooth > pair \"Sangam Call Box\". Allow calls (and contacts if asked).", fontSize = 12.sp, color = Color.Gray)
    }
    Section("Agent") {
        LangPicker(vm)
        Row(verticalAlignment = Alignment.CenterVertically) { Switch(auto, { vm.autoAnswer.value = it }); Spacer(Modifier.padding(4.dp)); Text("Answer incoming calls after 2 rings") }
        Text("Call: ${st.call}${if (st.caller.isNotEmpty()) " from ${st.caller}" else ""}" + (if (st.audioRate > 0) ", audio ${st.audioRate / 1000} kHz" else "") + (if (st.agentSpeaking) ", agent speaking" else ""), fontSize = 13.sp)
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            OutlinedButton(onClick = { vm.callBox.answer() }) { Text("Answer") }
            OutlinedButton(onClick = { vm.callBox.hangUp() }) { Text("Hang up") }
            OutlinedButton(onClick = { vm.callBox.send("audio_on") }) { Text("Audio to box") }
        }
    }
    Section("Test call out") {
        OutlinedTextField(number, { number = it }, label = { Text("Number to call") }, keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Phone), modifier = Modifier.fillMaxWidth())
        Row(verticalAlignment = Alignment.CenterVertically) {
            Checkbox(consent, { consent = it })
            Text("This is my own phone, or the person agreed to a test call from an AI.", fontSize = 12.sp)
        }
        Button(onClick = { vm.callBox.dial(number) }, enabled = consent && number.length >= 6) { Text("Call with the agent") }
    }
    if (st.turns.isNotEmpty()) Section("Turns on calls") {
        st.turns.takeLast(10).reversed().forEach { t ->
            Text("Caller: ${t.heard}\nAgent: ${t.reply}\nReady in ${t.firstAudioMs} ms (hearing ${t.asrMs}, thinking ${t.llmFirstSentenceMs}, voice ${t.ttsFirstMs})", fontSize = 12.sp)
        }
    }
    Section("Box log") {
        Spacer(Modifier.height(2.dp))
        st.log.take(40).forEach { Text(it, fontFamily = FontFamily.Monospace, fontSize = 11.sp) }
    }
}
