package com.sangam.app.ui.components

import com.sangam.app.R
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.selection.selectable
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.filled.Stop
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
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
import com.sangam.app.network.ApiClient
import com.sangam.app.network.VoiceDto
import com.sangam.app.network.VoicePreviewRequest
import com.sangam.app.network.isNotDeployedYet
import com.sangam.app.util.WavPlayer
import com.sangam.app.util.sampleChimeWav
import kotlinx.coroutines.launch

/**
 * Dialog listing the voices for [language] (stock and the business's own cloned ones) with a
 * play-preview button each. Calls [onPick] with the chosen voice id and its display name, or
 * [onDismiss]. Voices still being made (or that failed) are shown but cannot be picked.
 */
@Composable
fun VoicePickerDialog(language: String, selectedVoiceId: String?, onPick: (String, String) -> Unit, onDismiss: () -> Unit) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val player = remember { WavPlayer(context) }
    DisposableEffect(Unit) { onDispose { player.stop() } }

    var voices by remember { mutableStateOf<List<VoiceDto>>(emptyList()) }
    var loading by remember { mutableStateOf(true) }
    var preview by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    var chosen by remember { mutableStateOf(selectedVoiceId) }
    var playingId by remember { mutableStateOf<String?>(null) }
    var reload by remember { mutableStateOf(0) }

    LaunchedEffect(language, reload) {
        loading = true
        error = null
        try {
            val (list, isPreview) = VoiceLibrary.load(language)
            voices = list
            preview = isPreview
        } catch (e: Exception) {
            error = friendlyError(e, str(R.string.voices_action_load))
        }
        loading = false
    }

    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(str(R.string.voices_picker_title)) },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(
                    str(R.string.voices_picker_language, languageNameForCode(language)),
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                if (preview) {
                    Text(
                        str(R.string.preview_data_banner),
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                when {
                    loading -> LinearProgressIndicator(modifier = Modifier.fillMaxWidth())
                    error != null -> ErrorState(error!!, onRetry = { reload++ })
                    voices.isEmpty() -> Text(str(R.string.voices_none_for_language), style = MaterialTheme.typography.bodyMedium)
                    else -> LazyColumn(modifier = Modifier.heightIn(max = 420.dp)) {
                        items(voices, key = { it.id }) { v ->
                            val ready = v.isReady()
                            VoicePickerRow(
                                voice = v,
                                selected = chosen == v.id,
                                enabled = ready,
                                playing = playingId == v.id,
                                onSelect = { if (ready) chosen = v.id },
                                onPlay = {
                                    if (playingId == v.id) {
                                        player.stop()
                                    } else {
                                        scope.launch {
                                            playingId = v.id
                                            val ok = VoiceLibrary.playPreview(player, v, VoiceLibrary.sampleSentence(language), language) {
                                                if (playingId == v.id) playingId = null
                                            }
                                            if (!ok && playingId == v.id) playingId = null
                                        }
                                    }
                                },
                            )
                            HorizontalDivider()
                        }
                    }
                }
            }
        },
        confirmButton = {
            val pick = voices.firstOrNull { it.id == chosen && it.isReady() }
            PrimaryButton(onClick = { pick?.let { onPick(it.id, it.name) } }, enabled = pick != null) {
                Text(str(R.string.voices_picker_use))
            }
        },
        dismissButton = {
            TertiaryButton(onClick = onDismiss) { Text(str(R.string.voices_cancel)) }
        },
    )
}

@Composable
private fun VoicePickerRow(
    voice: VoiceDto,
    selected: Boolean,
    enabled: Boolean,
    playing: Boolean,
    onSelect: () -> Unit,
    onPlay: () -> Unit,
) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .selectable(selected = selected, enabled = enabled, role = Role.RadioButton, onClick = onSelect)
            .padding(vertical = 6.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        RadioButton(selected = selected, onClick = null, enabled = enabled)
        Column(modifier = Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            Text(voice.name, style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.SemiBold)
            voiceSubtitle(voice).takeIf { it.isNotBlank() }?.let {
                Text(it, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            VoiceBadges(voice)
        }
        IconButton(onClick = onPlay, enabled = voice.status != "failed" && voice.status != "processing") {
            Icon(
                if (playing) Icons.Default.Stop else Icons.Default.PlayArrow,
                contentDescription = if (playing) str(R.string.voices_stop_preview) else str(R.string.voices_play_preview, voice.name),
            )
        }
    }
}

/** "Your voice" for a cloned one, plus "Being made" / "Did not work" when it is not ready. */
@Composable
internal fun VoiceBadges(voice: VoiceDto) {
    val own = voice.kind == "cloned"
    val statusText = when (voice.status) {
        "processing" -> str(R.string.voices_status_processing)
        "failed" -> str(R.string.voices_status_failed)
        else -> null
    }
    if (!own && statusText == null) return
    Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        if (own) StatusLabel(str(R.string.voices_your_voice))
        if (statusText != null) {
            if (voice.status == "failed") {
                StatusLabel(
                    statusText,
                    container = MaterialTheme.colorScheme.errorContainer,
                    content = MaterialTheme.colorScheme.onErrorContainer,
                )
            } else {
                StatusLabel(
                    statusText,
                    container = MaterialTheme.colorScheme.surfaceContainerHighest,
                    content = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
    }
}

/** "Female . Warm and friendly" */
internal fun voiceSubtitle(v: VoiceDto): String {
    val gender = when (v.gender?.lowercase()) {
        "female" -> str(R.string.voices_gender_female)
        "male" -> str(R.string.voices_gender_male)
        null, "" -> null
        else -> humanize(v.gender.orEmpty())
    }
    return listOfNotNull(gender, v.description?.takeIf { it.isNotBlank() }).joinToString(" · ")
}

internal fun VoiceDto.isReady(): Boolean = (status ?: "ready") == "ready"

/**
 * Loads voices for the picker and the voices screen, falling back to sample voices while the
 * route is not deployed. Sample cloned voices added in preview mode live here so both screens
 * see them during the session.
 */
internal object VoiceLibrary {
    private val sampleStock = listOf(
        VoiceDto("kavya_hi_conversational", "Kavya", "hi", "female", "Warm and friendly, for shop calls", "stock", "ready", null),
        VoiceDto("rohan_hi_clear", "Rohan", "hi", "male", "Clear and calm", "stock", "ready", null),
        VoiceDto("anushka_hi_bright", "Anushka", "hi", "female", "Bright and quick", "stock", "ready", null),
        VoiceDto("arjun_en_professional", "Arjun", "en", "male", "Polite Indian English", "stock", "ready", null),
        VoiceDto("meera_en_friendly", "Meera", "en", "female", "Friendly Indian English", "stock", "ready", null),
        VoiceDto("lakshmi_te_gentle", "Lakshmi", "te", "female", "Gentle Telugu", "stock", "ready", null),
        VoiceDto("karthik_ta_steady", "Karthik", "ta", "male", "Steady Tamil", "stock", "ready", null),
        VoiceDto("priya_ta_warm", "Priya", "ta", "female", "Warm Tamil", "stock", "ready", null),
    )

    /** Voices cloned while in preview mode. */
    val sampleCloned = mutableListOf<VoiceDto>()

    /** Ordered list (stock first, then own) and whether it is sample data. */
    suspend fun load(language: String?): Pair<List<VoiceDto>, Boolean> = try {
        sorted(ApiClient.productApi.voices(language).orEmpty()) to false
    } catch (e: Exception) {
        if (!e.isNotDeployedYet()) throw e
        sorted((sampleStock + sampleCloned).filter { language == null || it.language == language }) to true
    }

    fun sorted(list: List<VoiceDto>): List<VoiceDto> =
        list.sortedWith(compareBy<VoiceDto> { if (it.kind == "cloned") 1 else 0 }.thenBy { it.name.lowercase() })

    /**
     * Plays the voice saying [text]. The stored preview_url is used for the standard sentence;
     * anything else is spoken by POST /voices/preview. Returns false if nothing could play.
     */
    suspend fun playPreview(player: WavPlayer, voice: VoiceDto, text: String, language: String?, onDone: () -> Unit): Boolean {
        val standard = text.trim() == sampleSentence(language).trim()
        val url = voice.preview_url
        if (standard && !url.isNullOrBlank()) {
            player.playUrl(url, onDone)
            return true
        }
        val bytes = try {
            ApiClient.productApi.previewVoice(VoicePreviewRequest(voice.id, text.trim(), language ?: voice.language)).bytes()
        } catch (e: Exception) {
            if (e.isNotDeployedYet()) sampleChimeWav() else return false
        }
        player.playBytes(bytes, onDone)
        return true
    }

    /*
     * Spoken content in the voice's own language, not app UI text, so it is not in the
     * localised string files (a Tamil phone must still hear a Hindi voice speak Hindi).
     */
    private val sentences = mapOf(
        "hi" to "नमस्ते, मैं आपकी दुकान की एआई सहायिका हूँ। बताइए, मैं आपकी क्या मदद कर सकती हूँ?",
        "en" to "Hello, I am the AI assistant for your shop. How can I help you today?",
    )

    fun sampleSentence(language: String?): String = sentences[language] ?: sentences.getValue("en")
}
