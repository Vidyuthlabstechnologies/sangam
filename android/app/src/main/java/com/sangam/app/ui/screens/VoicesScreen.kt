package com.sangam.app.ui.screens

import com.sangam.app.R
import android.Manifest
import android.content.pm.PackageManager
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.selection.toggleable
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Delete
import androidx.compose.material.icons.filled.Mic
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.Stop
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Checkbox
import androidx.compose.material3.ElevatedCard
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedCard
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import com.sangam.app.network.ApiClient
import com.sangam.app.network.ConsentScriptDto
import com.sangam.app.network.ConsentScriptRequest
import com.sangam.app.network.serverDetail
import com.sangam.app.network.VoiceDto
import com.sangam.app.network.isNotDeployedYet
import com.sangam.app.ui.components.BackButton
import com.sangam.app.ui.components.ErrorState
import com.sangam.app.ui.components.FitText
import com.sangam.app.ui.components.PrimaryButton
import com.sangam.app.ui.components.SecondaryButton
import com.sangam.app.ui.components.TertiaryButton
import com.sangam.app.ui.components.VoiceBadges
import com.sangam.app.ui.components.VoiceLibrary
import com.sangam.app.ui.components.friendlyError
import com.sangam.app.ui.components.isReady
import com.sangam.app.ui.components.languageNameForCode
import com.sangam.app.ui.components.str
import com.sangam.app.ui.components.voiceSubtitle
import com.sangam.app.util.WavPlayer
import com.sangam.app.util.WavRecorder
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.RequestBody.Companion.asRequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import retrofit2.HttpException
import java.io.File

/** The languages agents speak, as API codes; shown in their own script. */
private val VOICE_LANGUAGE_CODES = listOf("hi", "en", "te", "ta", "kn", "ml", "mr", "gu", "bn", "pa", "od")

private const val MIN_CLONE_MS = 20_000L
private const val MAX_CLONE_MS = 180_000L

/**
 * The voice library: listen to stock voices in each language, and clone the owner's own
 * voice by reading a short passage aloud.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun VoicesScreen(onBack: () -> Unit) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val player = remember { WavPlayer(context) }
    DisposableEffect(Unit) { onDispose { player.stop() } }

    var language by remember { mutableStateOf("hi") }
    var voices by remember { mutableStateOf<List<VoiceDto>>(emptyList()) }
    var loading by remember { mutableStateOf(true) }
    var error by remember { mutableStateOf<String?>(null) }
    var preview by remember { mutableStateOf(false) }
    var sampleText by remember { mutableStateOf(VoiceLibrary.sampleSentence("hi")) }
    var playingId by remember { mutableStateOf<String?>(null) }
    var playError by remember { mutableStateOf<String?>(null) }
    var cloning by remember { mutableStateOf(false) }
    var deleteTarget by remember { mutableStateOf<VoiceDto?>(null) }
    var notice by remember { mutableStateOf<String?>(null) }
    var reload by remember { mutableIntStateOf(0) }

    suspend fun refresh(showSpinner: Boolean = true) {
        if (showSpinner) loading = true
        error = null
        try {
            val (list, isPreview) = VoiceLibrary.load(language)
            voices = list
            preview = isPreview
        } catch (e: Exception) {
            if (showSpinner) error = friendlyError(e, str(R.string.voices_action_load))
        }
        loading = false
    }

    LaunchedEffect(language) { sampleText = VoiceLibrary.sampleSentence(language) }
    LaunchedEffect(language, reload) { refresh() }
    // A cloned voice takes a few minutes; check again quietly while one is being made.
    LaunchedEffect(voices, preview) {
        if (!preview && voices.any { it.status == "processing" }) {
            delay(15_000)
            refresh(showSpinner = false)
        }
    }

    Scaffold(
        topBar = {
            TopAppBar(
                title = { FitText(if (cloning) str(R.string.voices_clone_title) else str(R.string.voices_title)) },
                navigationIcon = { BackButton(onBack = { if (cloning) cloning = false else onBack() }) },
                actions = {
                    if (!cloning) {
                        IconButton(onClick = { reload++ }) {
                            Icon(Icons.Default.Refresh, contentDescription = str(R.string.voices_refresh))
                        }
                    }
                },
            )
        },
    ) { padding ->
        BackHandler(enabled = cloning) { cloning = false }
        if (cloning) {
            CloneVoiceFlow(
                language = language,
                preview = preview,
                modifier = Modifier.padding(padding),
                onCancel = { cloning = false },
                onCloned = {
                    cloning = false
                    notice = str(R.string.voices_clone_sent)
                    reload++
                },
            )
            return@Scaffold
        }

        LazyColumn(
            modifier = Modifier.fillMaxSize().padding(padding),
            contentPadding = PaddingValues(16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            if (preview) {
                item { PreviewBanner() }
            }
            item {
                Text(str(R.string.voices_language), style = MaterialTheme.typography.titleSmall)
                Spacer(Modifier.size(6.dp))
                LazyRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    items(VOICE_LANGUAGE_CODES) { code ->
                        FilterChip(
                            selected = language == code,
                            onClick = { if (language != code) { player.stop(); language = code } },
                            label = { Text(languageNameForCode(code)) },
                        )
                    }
                }
            }
            item {
                OutlinedTextField(
                    value = sampleText,
                    onValueChange = { sampleText = it.take(300) },
                    label = { Text(str(R.string.voices_sample_label)) },
                    supportingText = { Text(str(R.string.voices_sample_help)) },
                    modifier = Modifier.fillMaxWidth(),
                    maxLines = 4,
                )
            }
            notice?.let { n ->
                item {
                    OutlinedCard(modifier = Modifier.fillMaxWidth()) {
                        Text(n, modifier = Modifier.padding(16.dp), style = MaterialTheme.typography.bodyMedium)
                    }
                }
            }
            playError?.let { pe -> item { Text(pe, color = MaterialTheme.colorScheme.error) } }
            item {
                ElevatedCard(modifier = Modifier.fillMaxWidth()) {
                    Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        Text(str(R.string.voices_clone_card_title), style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
                        Text(
                            str(R.string.voices_clone_card_body),
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                        PrimaryButton(onClick = { player.stop(); notice = null; cloning = true }) {
                            Icon(Icons.Default.Mic, contentDescription = null)
                            Spacer(Modifier.width(8.dp))
                            Text(str(R.string.voices_clone_start))
                        }
                    }
                }
            }
            when {
                loading && voices.isEmpty() -> item { LinearProgressIndicator(modifier = Modifier.fillMaxWidth()) }
                error != null -> item { ErrorState(error!!, onRetry = { reload++ }) }
                voices.isEmpty() -> item {
                    Text(str(R.string.voices_none_for_language), style = MaterialTheme.typography.bodyMedium)
                }
            }
            val stock = voices.filter { it.kind != "cloned" }
            val own = voices.filter { it.kind == "cloned" }
            if (stock.isNotEmpty()) {
                item { Text(str(R.string.voices_stock_heading), style = MaterialTheme.typography.titleMedium) }
                items(stock, key = { it.id }) { v ->
                    VoiceCard(
                        voice = v,
                        playing = playingId == v.id,
                        onPlay = {
                            if (playingId == v.id) {
                                player.stop()
                            } else {
                                playError = null
                                scope.launch {
                                    playingId = v.id
                                    val ok = VoiceLibrary.playPreview(player, v, sampleText.ifBlank { VoiceLibrary.sampleSentence(language) }, language) {
                                        if (playingId == v.id) playingId = null
                                    }
                                    if (!ok) {
                                        if (playingId == v.id) playingId = null
                                        playError = str(R.string.voices_preview_failed)
                                    }
                                }
                            }
                        },
                        onDelete = null,
                    )
                }
            }
            if (own.isNotEmpty()) {
                item { Text(str(R.string.voices_own_heading), style = MaterialTheme.typography.titleMedium) }
                items(own, key = { it.id }) { v ->
                    VoiceCard(
                        voice = v,
                        playing = playingId == v.id,
                        onPlay = {
                            if (playingId == v.id) {
                                player.stop()
                            } else {
                                playError = null
                                scope.launch {
                                    playingId = v.id
                                    val ok = VoiceLibrary.playPreview(player, v, sampleText.ifBlank { VoiceLibrary.sampleSentence(language) }, language) {
                                        if (playingId == v.id) playingId = null
                                    }
                                    if (!ok) {
                                        if (playingId == v.id) playingId = null
                                        playError = str(R.string.voices_preview_failed)
                                    }
                                }
                            }
                        },
                        onDelete = { deleteTarget = v },
                    )
                }
            }
            item { Spacer(Modifier.size(24.dp)) }
        }
    }

    deleteTarget?.let { target ->
        var busy by remember(target.id) { mutableStateOf(false) }
        var deleteError by remember(target.id) { mutableStateOf<String?>(null) }
        AlertDialog(
            onDismissRequest = { if (!busy) deleteTarget = null },
            title = { Text(str(R.string.voices_delete_title, target.name)) },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(str(R.string.voices_delete_body))
                    deleteError?.let { Text(it, color = MaterialTheme.colorScheme.error) }
                }
            },
            confirmButton = {
                PrimaryButton(
                    enabled = !busy,
                    onClick = {
                        busy = true
                        deleteError = null
                        scope.launch {
                            try {
                                if (!preview) {
                                    val resp = ApiClient.productApi.deleteVoice(target.id)
                                    if (!resp.isSuccessful) throw HttpException(resp)
                                }
                                VoiceLibrary.sampleCloned.removeAll { it.id == target.id }
                                voices = voices.filterNot { it.id == target.id }
                                if (playingId == target.id) player.stop()
                                deleteTarget = null
                            } catch (e: Exception) {
                                if (e.isNotDeployedYet()) {
                                    VoiceLibrary.sampleCloned.removeAll { it.id == target.id }
                                    voices = voices.filterNot { it.id == target.id }
                                    deleteTarget = null
                                } else {
                                    deleteError = friendlyError(e, str(R.string.voices_action_delete))
                                }
                            }
                            busy = false
                        }
                    },
                ) { Text(str(R.string.voices_delete_confirm)) }
            },
            dismissButton = {
                TertiaryButton(onClick = { deleteTarget = null }, enabled = !busy) { Text(str(R.string.voices_cancel)) }
            },
        )
    }
}

@Composable
private fun PreviewBanner() {
    OutlinedCard(modifier = Modifier.fillMaxWidth()) {
        Text(
            str(R.string.preview_data_banner),
            modifier = Modifier.padding(12.dp),
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
}

@Composable
private fun VoiceCard(voice: VoiceDto, playing: Boolean, onPlay: () -> Unit, onDelete: (() -> Unit)?) {
    ElevatedCard(modifier = Modifier.fillMaxWidth()) {
        Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Text(voice.name, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
            voiceSubtitle(voice).takeIf { it.isNotBlank() }?.let {
                Text(it, style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            VoiceBadges(voice)
            when (voice.status) {
                "processing" -> Text(
                    str(R.string.voices_processing_help),
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                "failed" -> Text(
                    str(R.string.voices_failed_help),
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.error,
                )
            }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                SecondaryButton(onClick = onPlay, enabled = voice.isReady()) {
                    Icon(if (playing) Icons.Default.Stop else Icons.Default.PlayArrow, contentDescription = null)
                    Spacer(Modifier.width(6.dp))
                    Text(if (playing) str(R.string.voices_stop) else str(R.string.voices_listen))
                }
                if (onDelete != null) {
                    TertiaryButton(onClick = onDelete) {
                        Icon(Icons.Default.Delete, contentDescription = null)
                        Spacer(Modifier.width(6.dp))
                        Text(str(R.string.voices_delete))
                    }
                }
            }
        }
    }
}

/**
 * Consent, a passage to read, the recording itself, then the upload. The recording is a
 * 16 kHz mono WAV in cacheDir; nothing leaves the phone until the owner taps "Make my voice".
 */
@Composable
private fun CloneVoiceFlow(
    language: String,
    preview: Boolean,
    modifier: Modifier,
    onCancel: () -> Unit,
    onCloned: () -> Unit,
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val wavFile = remember { File(context.cacheDir, "voice_clone.wav") }
    val recorder = remember { WavRecorder(wavFile) }
    val player = remember { WavPlayer(context) }
    DisposableEffect(Unit) {
        onDispose {
            recorder.stop()
            player.stop()
        }
    }

    var name by remember { mutableStateOf(str(R.string.voices_clone_default_name)) }
    var message by remember { mutableStateOf<String?>(null) }
    var consent by remember { mutableStateOf(false) }
    var ownVoice by remember { mutableStateOf(true) }
    var script by remember { mutableStateOf<ConsentScriptDto?>(null) }
    var scriptLoading by remember { mutableStateOf(false) }
    var scriptUnavailable by remember { mutableStateOf(false) }

    // The server writes a consent script with two code words for each attempt (it expires
    // after 15 minutes). In preview, or before that route exists, a local passage stands in.
    suspend fun fetchScript() {
        if (preview) return
        scriptLoading = true
        try {
            script = ApiClient.productApi.consentScript(ConsentScriptRequest(language, name.trim().ifBlank { str(R.string.voices_clone_default_name) }))
        } catch (e: Exception) {
            if (e.isNotDeployedYet()) scriptUnavailable = true else message = friendlyError(e, str(R.string.voices_action_script))
        }
        scriptLoading = false
    }
    var recording by remember { mutableStateOf(false) }
    var elapsedMs by remember { mutableLongStateOf(0L) }
    var level by remember { mutableFloatStateOf(0f) }
    var recorded by remember { mutableStateOf<File?>(null) }
    var recordedMs by remember { mutableLongStateOf(0L) }
    var playingBack by remember { mutableStateOf(false) }
    var uploading by remember { mutableStateOf(false) }

    fun stopRecording() {
        val file = recorder.stop()
        recordedMs = recorder.durationMs
        recording = false
        recorded = file
        message = if (file != null && recordedMs < MIN_CLONE_MS) str(R.string.voices_too_short) else null
    }

    fun startRecording() {
        player.stop()
        recorded = null
        recordedMs = 0
        elapsedMs = 0
        message = null
        if (recorder.start()) {
            recording = true
        } else {
            message = str(R.string.voices_mic_busy)
        }
    }

    val micPermission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        if (granted) startRecording() else message = str(R.string.voices_mic_needed)
    }

    LaunchedEffect(recording) {
        while (recording) {
            elapsedMs = recorder.durationMs
            level = recorder.level
            if (elapsedMs >= MAX_CLONE_MS) {
                stopRecording()
                break
            }
            delay(100)
        }
        level = 0f
    }

    val serverScript = script
    val passage = if (serverScript != null) {
        language to listOfNotNull(serverScript.text, serverScript.continue_text?.takeIf { it.isNotBlank() }).joinToString("\n\n")
    } else clonePassage(language)
    val passageIsFallback = serverScript == null && passage.first != language
    val canUpload = consent && name.isNotBlank() && recorded != null && recordedMs >= MIN_CLONE_MS && !recording && !uploading

    LazyColumn(
        modifier = modifier.fillMaxSize(),
        contentPadding = PaddingValues(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        item {
            ElevatedCard(modifier = Modifier.fillMaxWidth()) {
                Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(str(R.string.voices_clone_how_title), style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
                    Text(str(R.string.voices_clone_how_1), style = MaterialTheme.typography.bodyMedium)
                    Text(str(R.string.voices_clone_how_2), style = MaterialTheme.typography.bodyMedium)
                    Text(str(R.string.voices_clone_how_3), style = MaterialTheme.typography.bodyMedium)
                    Text(
                        str(R.string.voices_clone_rule),
                        style = MaterialTheme.typography.bodyMedium,
                        fontWeight = FontWeight.SemiBold,
                    )
                }
            }
        }
        item {
            OutlinedTextField(
                value = name,
                onValueChange = { name = it.take(40) },
                label = { Text(str(R.string.voices_clone_name)) },
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
            )
        }
        item {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .toggleable(value = consent, role = Role.Checkbox, onValueChange = { consent = it }),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Checkbox(checked = consent, onCheckedChange = null)
                Text(str(R.string.voices_clone_consent_speaker), style = MaterialTheme.typography.bodyMedium, modifier = Modifier.weight(1f))
            }
        }
        item {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .toggleable(value = ownVoice, role = Role.Checkbox, onValueChange = { ownVoice = it }),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Checkbox(checked = ownVoice, onCheckedChange = null)
                Text(str(R.string.voices_clone_own_voice), style = MaterialTheme.typography.bodyMedium, modifier = Modifier.weight(1f))
            }
        }
        if (!preview && serverScript == null && !scriptUnavailable) {
            item {
                PrimaryButton(
                    onClick = { scope.launch { fetchScript() } },
                    enabled = consent && name.isNotBlank() && !scriptLoading,
                    modifier = Modifier.fillMaxWidth(),
                ) { Text(if (scriptLoading) str(R.string.voices_script_loading) else str(R.string.voices_get_script)) }
            }
        }
        item {
            OutlinedCard(modifier = Modifier.fillMaxWidth()) {
                Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(str(R.string.voices_clone_passage_title), style = MaterialTheme.typography.titleSmall)
                    if (passageIsFallback) {
                        Text(
                            str(R.string.voices_clone_passage_fallback, languageNameForCode(language)),
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                    if (serverScript != null) {
                        Text(
                            serverScript.instructions?.takeIf { it.isNotBlank() } ?: str(R.string.voices_script_hint),
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                    Text(passage.second, style = MaterialTheme.typography.bodyLarge)
                }
            }
        }
        item {
            ElevatedCard(modifier = Modifier.fillMaxWidth()) {
                Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    val shownMs = if (recording) elapsedMs else recordedMs
                    Text(
                        str(R.string.voices_timer, formatClock(shownMs), formatClock(MAX_CLONE_MS)),
                        style = MaterialTheme.typography.headlineSmall,
                        fontWeight = FontWeight.Bold,
                    )
                    if (recording) {
                        Text(str(R.string.voices_level), style = MaterialTheme.typography.labelMedium)
                        LinearProgressIndicator(progress = { level }, modifier = Modifier.fillMaxWidth())
                        val left = MIN_CLONE_MS - elapsedMs
                        Text(
                            if (left > 0) str(R.string.voices_keep_going, ((left + 999) / 1000).toInt())
                            else str(R.string.voices_enough_now),
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    } else if (recorded == null) {
                        Text(
                            str(R.string.voices_min_hint),
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                    when {
                        recording -> PrimaryButton(onClick = { stopRecording() }, modifier = Modifier.fillMaxWidth()) {
                            Icon(Icons.Default.Stop, contentDescription = null)
                            Spacer(Modifier.width(8.dp))
                            Text(str(R.string.voices_stop_recording))
                        }
                        recorded == null -> PrimaryButton(
                            onClick = {
                                val granted = ContextCompat.checkSelfPermission(context, Manifest.permission.RECORD_AUDIO) ==
                                    PackageManager.PERMISSION_GRANTED
                                if (granted) startRecording() else micPermission.launch(Manifest.permission.RECORD_AUDIO)
                            },
                            enabled = consent && !uploading && (preview || serverScript != null || scriptUnavailable),
                            modifier = Modifier.fillMaxWidth(),
                        ) {
                            Icon(Icons.Default.Mic, contentDescription = null)
                            Spacer(Modifier.width(8.dp))
                            Text(str(R.string.voices_start_recording))
                        }
                        else -> Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            SecondaryButton(
                                onClick = {
                                    if (playingBack) {
                                        player.stop()
                                    } else {
                                        recorded?.let { f ->
                                            playingBack = true
                                            player.playFile(f) { playingBack = false }
                                        }
                                    }
                                },
                                enabled = !uploading,
                            ) {
                                Icon(if (playingBack) Icons.Default.Stop else Icons.Default.PlayArrow, contentDescription = null)
                                Spacer(Modifier.width(6.dp))
                                Text(if (playingBack) str(R.string.voices_stop) else str(R.string.voices_play_back))
                            }
                            TertiaryButton(
                                onClick = {
                                    val granted = ContextCompat.checkSelfPermission(context, Manifest.permission.RECORD_AUDIO) ==
                                        PackageManager.PERMISSION_GRANTED
                                    if (granted) startRecording() else micPermission.launch(Manifest.permission.RECORD_AUDIO)
                                },
                                enabled = !uploading,
                            ) { Text(str(R.string.voices_record_again)) }
                        }
                    }
                    if (!consent && !recording) {
                        Text(
                            str(R.string.voices_consent_first),
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
            }
        }
        message?.let { m -> item { Text(m, color = MaterialTheme.colorScheme.error) } }
        if (uploading) {
            item { LinearProgressIndicator(modifier = Modifier.fillMaxWidth()) }
        }
        item {
            PrimaryButton(
                onClick = {
                    val file = recorded ?: return@PrimaryButton
                    player.stop()
                    uploading = true
                    message = null
                    scope.launch {
                        try {
                            val challenge = script?.challenge_id
                            if (preview || challenge == null) {
                                VoiceLibrary.sampleCloned += localClone(name.trim(), language)
                            } else {
                                uploadClone(file, name.trim(), language, challenge, ownVoice)
                            }
                            onCloned()
                        } catch (e: Exception) {
                            val http = e as? retrofit2.HttpException
                            when {
                                e.isNotDeployedYet() -> {
                                    VoiceLibrary.sampleCloned += localClone(name.trim(), language)
                                    onCloned()
                                }
                                // Consent not heard or a poor take: the server's words say what to fix, same script.
                                http?.code() == 422 || http?.code() == 409 ->
                                    message = http.serverDetail() ?: friendlyError(e, str(R.string.voices_action_upload))
                                http?.code() == 410 -> {
                                    script = null
                                    recorded = null
                                    message = str(R.string.voices_script_expired)
                                }
                                else -> message = friendlyError(e, str(R.string.voices_action_upload))
                            }
                        }
                        uploading = false
                    }
                },
                enabled = canUpload,
                modifier = Modifier.fillMaxWidth(),
            ) { Text(if (uploading) str(R.string.voices_uploading) else str(R.string.voices_make_voice)) }
        }
        item {
            TertiaryButton(onClick = onCancel, enabled = !uploading, modifier = Modifier.fillMaxWidth()) {
                Text(str(R.string.voices_cancel))
            }
        }
        item { Spacer(Modifier.size(24.dp)) }
    }
}

private suspend fun uploadClone(file: File, name: String, language: String, challengeId: String, ownVoice: Boolean): VoiceDto {
    val text = "text/plain".toMediaType()
    val audio = MultipartBody.Part.createFormData("audio", "voice.wav", file.asRequestBody("audio/wav".toMediaType()))
    return ApiClient.productApi.cloneVoice(
        name = name.toRequestBody(text),
        language = language.toRequestBody(text),
        challengeId = challengeId.toRequestBody(text),
        consent = "true".toRequestBody(text),
        speakerIsOwner = ownVoice.toString().toRequestBody(text),
        audio = audio,
    )
}

private fun localClone(name: String, language: String) = VoiceDto(
    id = "own_${System.currentTimeMillis()}",
    name = name.ifBlank { str(R.string.voices_clone_default_name) },
    language = language,
    gender = null,
    description = null,
    kind = "cloned",
    status = "processing",
    preview_url = null,
)

private fun formatClock(ms: Long): String {
    val s = (ms / 1000).coerceAtLeast(0)
    return "%d:%02d".format(s / 60, s % 60)
}

/*
 * Reading passages are spoken content in the voice's own language, not app UI text, so they
 * stay out of the localised string files. Each takes about a minute read slowly; the owner
 * reads it again to reach two or three minutes. Returns (language used, passage).
 */
private val CLONE_PASSAGES = mapOf(
    "hi" to "नमस्ते, आज मौसम बहुत अच्छा है। हमारी दुकान सुबह नौ बजे खुलती है और रात नौ बजे बंद होती है। " +
        "हमारे यहाँ रोज़ ताज़ा सामान आता है, और हम घर तक मुफ़्त डिलीवरी भी करते हैं। " +
        "अगर आपको कोई चीज़ चाहिए, तो बस फ़ोन कीजिए और अपना पता बताइए। हम आधे घंटे में सामान पहुँचा देंगे। " +
        "भुगतान आप नकद, यूपीआई या कार्ड से कर सकते हैं। त्योहारों के समय हम खास छूट भी देते हैं, " +
        "इसलिए हमारी नई पेशकश के बारे में पूछना न भूलें। हमारे ग्राहक ही हमारी सबसे बड़ी ताकत हैं। " +
        "आपकी हर बात हमारे लिए ज़रूरी है, और हम हमेशा आपकी मदद के लिए तैयार हैं। " +
        "क्या आप कल आ सकते हैं? ठीक है, आपका नाम लिख लिया गया है। धन्यवाद, आपका दिन शुभ हो।",
    "en" to "Hello, and thank you for calling. Our shop opens at nine in the morning and closes at nine at night. " +
        "Fresh stock arrives every day, and we offer free home delivery in the neighbourhood. " +
        "If you need something, just call us and tell us your address; we will bring it within half an hour. " +
        "You can pay by cash, UPI or card. During the festival season we also give special discounts, " +
        "so do ask about our latest offers. Our customers are our biggest strength. " +
        "Every question you have matters to us, and we are always happy to help. " +
        "Can you come in tomorrow afternoon? Wonderful, I will note down your name. Thank you, and have a lovely day.",
)

private fun clonePassage(language: String): Pair<String, String> =
    CLONE_PASSAGES[language]?.let { language to it } ?: ("en" to CLONE_PASSAGES.getValue("en"))
