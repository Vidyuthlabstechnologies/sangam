package com.sangam.app.ui.screens

import android.content.ActivityNotFoundException
import android.content.Context
import android.content.Intent
import android.media.MediaPlayer
import android.net.Uri
import android.widget.Toast
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.CallMade
import androidx.compose.material.icons.automirrored.filled.CallReceived
import androidx.compose.material.icons.filled.Call
import androidx.compose.material.icons.filled.CheckCircle
import androidx.compose.material.icons.filled.Pause
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.filled.Share
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ElevatedCard
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilledIconButton
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Slider
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.sangam.app.R
import com.sangam.app.network.ApiClient
import com.sangam.app.network.CallDetailDto
import com.sangam.app.network.CallTurnDto
import com.sangam.app.network.isNotDeployedYet
import com.sangam.app.ui.components.BackButton
import com.sangam.app.ui.components.ErrorState
import com.sangam.app.ui.components.FitText
import com.sangam.app.ui.components.PrimaryButton
import com.sangam.app.ui.components.SecondaryButton
import com.sangam.app.ui.components.StatusLabel
import com.sangam.app.ui.components.displayPhone
import com.sangam.app.ui.components.friendlyError
import com.sangam.app.ui.components.humanize
import com.sangam.app.ui.components.str
import com.sangam.app.util.ServerTime
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.File

/**
 * One call: who it was, what they wanted, what the agent did, the recording and the
 * conversation, with Call back and Share.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun CallDetailScreen(callId: String, onBack: () -> Unit) {
    val scope = rememberCoroutineScope()
    val context = LocalContext.current
    var call by remember { mutableStateOf<CallDetailDto?>(null) }
    var loading by remember { mutableStateOf(true) }
    var error by remember { mutableStateOf<String?>(null) }
    var preview by remember { mutableStateOf(false) }

    suspend fun load() {
        loading = true
        error = null
        val sample = CallsPreview.detail(callId)
        if (sample != null && callId.startsWith("sample-")) {
            call = sample
            preview = true
            loading = false
            return
        }
        try {
            call = ApiClient.productApi.call(callId)
            preview = false
        } catch (e: Exception) {
            if (e.isNotDeployedYet() && sample != null) {
                call = sample
                preview = true
            } else {
                error = friendlyError(e, str(R.string.calls_action_load_call))
            }
        }
        loading = false
    }

    LaunchedEffect(callId) { load() }

    Scaffold(
        topBar = {
            TopAppBar(
                title = { FitText(str(R.string.calls_detail_title)) },
                navigationIcon = { BackButton(onBack) },
            )
        },
    ) { padding ->
        val c = call
        LazyColumn(
            modifier = Modifier.fillMaxSize().padding(padding),
            contentPadding = PaddingValues(16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            if (preview) item { CallsPreviewBanner() }
            if (loading) item { LinearProgressIndicator(modifier = Modifier.fillMaxWidth()) }
            val err = error
            if (err != null) {
                item { ErrorState(err, onRetry = { scope.launch { load() } }) }
            }
            if (c != null) {
                item { CallHeader(c) }
                item { CallButtons(c, preview, context) }
                c.summary?.takeIf { it.isNotBlank() }?.let { summary ->
                    item {
                        DetailSection(str(R.string.calls_summary)) {
                            Text(summary, style = MaterialTheme.typography.bodyLarge)
                        }
                    }
                }
                val extracted = c.extracted.orEmpty().filterValues { it != null && it.toString().isNotBlank() }
                if (extracted.isNotEmpty()) {
                    item {
                        DetailSection(str(R.string.calls_what_caller_wanted)) {
                            extracted.entries.forEachIndexed { i, (k, v) ->
                                if (i > 0) HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                                Column(Modifier.padding(vertical = 6.dp)) {
                                    Text(humanize(k), style = MaterialTheme.typography.labelLarge, color = MaterialTheme.colorScheme.onSurfaceVariant)
                                    Text(extractedValue(v), style = MaterialTheme.typography.bodyLarge)
                                }
                            }
                        }
                    }
                }
                val actions = c.actions.orEmpty().filter { it.isNotBlank() }
                if (actions.isNotEmpty()) {
                    item {
                        DetailSection(str(R.string.calls_actions_taken)) {
                            actions.forEach { a ->
                                Row(verticalAlignment = Alignment.Top, modifier = Modifier.padding(vertical = 4.dp)) {
                                    Icon(
                                        Icons.Default.CheckCircle,
                                        contentDescription = null,
                                        tint = MaterialTheme.colorScheme.onSurfaceVariant,
                                        modifier = Modifier.size(20.dp),
                                    )
                                    Spacer(Modifier.size(8.dp))
                                    Text(a, style = MaterialTheme.typography.bodyLarge)
                                }
                            }
                        }
                    }
                }
                item {
                    DetailSection(str(R.string.calls_recording)) {
                        when {
                            preview -> Text(str(R.string.calls_recording_preview), color = MaterialTheme.colorScheme.onSurfaceVariant)
                            !c.has_recording -> Text(str(R.string.calls_no_recording), color = MaterialTheme.colorScheme.onSurfaceVariant)
                            else -> RecordingPlayer(c.id)
                        }
                    }
                }
                item {
                    Text(str(R.string.calls_transcript), style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
                }
                val turns = c.transcript.orEmpty().filter { it.text.isNotBlank() }
                if (turns.isEmpty()) {
                    item { Text(str(R.string.calls_no_transcript), color = MaterialTheme.colorScheme.onSurfaceVariant) }
                } else {
                    items(turns) { CallTranscriptBubble(it) }
                }
                item { Spacer(Modifier.height(24.dp)) }
            }
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun CallHeader(c: CallDetailDto) {
    val inbound = c.direction == "inbound"
    val number = callOtherNumber(c.direction, c.from_number, c.to_number)
    ElevatedCard(modifier = Modifier.fillMaxWidth()) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Icon(
                    if (inbound) Icons.AutoMirrored.Filled.CallReceived else Icons.AutoMirrored.Filled.CallMade,
                    contentDescription = null,
                    tint = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                Spacer(Modifier.size(8.dp))
                Text(
                    number?.let { displayPhone(it) } ?: str(R.string.calls_unknown_number),
                    style = MaterialTheme.typography.headlineSmall,
                    fontWeight = FontWeight.Bold,
                )
            }
            FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                StatusLabel(if (inbound) str(R.string.calls_incoming_from) else str(R.string.calls_outgoing_to))
                CallOutcomeLabel(c.outcome)
            }
            c.agent_name?.takeIf { it.isNotBlank() }?.let {
                Text(str(R.string.calls_agent_label, it), style = MaterialTheme.typography.bodyMedium)
            }
            val meta = listOfNotNull(
                ServerTime.label(c.started_at).takeIf { it.isNotBlank() },
                c.duration_seconds?.let { str(R.string.calls_duration_label, formatCallDuration(it)) },
            ).joinToString("  ·  ")
            if (meta.isNotBlank()) {
                Text(meta, style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun CallButtons(c: CallDetailDto, preview: Boolean, context: Context) {
    val number = callOtherNumber(c.direction, c.from_number, c.to_number)
    FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        // Sample numbers are placeholders, so calling back is off in preview.
        PrimaryButton(
            onClick = {
                if (number != null) {
                    try {
                        context.startActivity(Intent(Intent.ACTION_DIAL, Uri.parse("tel:" + Uri.encode(number))))
                    } catch (_: ActivityNotFoundException) {
                        Toast.makeText(context, str(R.string.calls_no_dialer), Toast.LENGTH_SHORT).show()
                    }
                }
            },
            enabled = number != null && !preview,
        ) {
            Icon(Icons.Default.Call, contentDescription = null, modifier = Modifier.size(18.dp))
            Spacer(Modifier.size(8.dp))
            Text(str(R.string.calls_call_back))
        }
        SecondaryButton(onClick = {
            val who = number?.let { displayPhone(it) } ?: str(R.string.calls_unknown_number)
            val text = str(
                R.string.calls_share_text,
                ServerTime.label(c.started_at),
                who,
                c.agent_name.orEmpty(),
                c.summary.orEmpty(),
            ).trim()
            val send = Intent(Intent.ACTION_SEND).apply {
                type = "text/plain"
                putExtra(Intent.EXTRA_TEXT, text)
            }
            try {
                context.startActivity(Intent.createChooser(send, null))
            } catch (_: ActivityNotFoundException) {
            }
        }) {
            Icon(Icons.Default.Share, contentDescription = null, modifier = Modifier.size(18.dp))
            Spacer(Modifier.size(8.dp))
            Text(str(R.string.calls_share_summary))
        }
    }
}

@Composable
private fun DetailSection(title: String, content: @Composable () -> Unit) {
    ElevatedCard(modifier = Modifier.fillMaxWidth()) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Text(title, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
            content()
        }
    }
}

/** Gson turns JSON numbers into Doubles: 2.0 reads as "2", lists as "a, b". */
private fun extractedValue(v: Any?): String = when (v) {
    null -> ""
    is Double -> if (v % 1.0 == 0.0 && kotlin.math.abs(v) < 1e15) v.toLong().toString() else v.toString()
    is Boolean -> if (v) str(R.string.calls_yes) else str(R.string.calls_no)
    is Collection<*> -> v.filterNotNull().joinToString(", ") { extractedValue(it) }
    is Map<*, *> -> v.entries.joinToString(", ") { "${humanize(it.key.toString())}: ${extractedValue(it.value)}" }
    else -> v.toString()
}

@Composable
private fun CallTranscriptBubble(turn: CallTurnDto) {
    val isAgent = turn.role.lowercase() in setOf("agent", "assistant", "ai", "bot")
    Box(Modifier.fillMaxWidth(), contentAlignment = if (isAgent) Alignment.CenterEnd else Alignment.CenterStart) {
        Surface(
            color = if (isAgent) MaterialTheme.colorScheme.secondaryContainer else MaterialTheme.colorScheme.surfaceContainerHigh,
            contentColor = if (isAgent) MaterialTheme.colorScheme.onSecondaryContainer else MaterialTheme.colorScheme.onSurface,
            shape = RoundedCornerShape(
                topStart = 16.dp,
                topEnd = 16.dp,
                bottomStart = if (isAgent) 16.dp else 4.dp,
                bottomEnd = if (isAgent) 4.dp else 16.dp,
            ),
            modifier = Modifier.widthIn(max = 320.dp),
        ) {
            Column(Modifier.padding(horizontal = 12.dp, vertical = 8.dp)) {
                val who = if (isAgent) str(R.string.calls_role_agent) else str(R.string.calls_role_caller)
                val at = turn.at_seconds?.let { "  ·  " + formatCallDuration(it.toInt()) }.orEmpty()
                Text(who + at, style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                Text(turn.text, style = MaterialTheme.typography.bodyLarge)
            }
        }
    }
}

/**
 * Downloads the recording into the cache once (bearer auth goes through the API client),
 * then plays it with MediaPlayer. The player is released when the screen goes away.
 */
@Composable
private fun RecordingPlayer(callId: String) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var player by remember { mutableStateOf<MediaPlayer?>(null) }
    var downloading by remember { mutableStateOf(false) }
    var failed by remember { mutableStateOf<String?>(null) }
    var playing by remember { mutableStateOf(false) }
    var positionMs by remember { mutableIntStateOf(0) }
    var durationMs by remember { mutableIntStateOf(0) }
    var dragging by remember { mutableStateOf(false) }
    var dragValue by remember { mutableFloatStateOf(0f) }

    DisposableEffect(callId) {
        onDispose {
            player?.let {
                runCatching { if (it.isPlaying) it.stop() }
                it.release()
            }
            player = null
        }
    }

    LaunchedEffect(playing, player) {
        val p = player ?: return@LaunchedEffect
        while (playing && isActive) {
            if (!dragging) positionMs = runCatching { p.currentPosition }.getOrDefault(positionMs)
            delay(250)
        }
    }

    fun start() {
        downloading = true
        failed = null
        scope.launch {
            val file = try {
                withContext(Dispatchers.IO) { downloadRecording(context, callId) }
            } catch (e: Exception) {
                failed = friendlyError(e, str(R.string.calls_action_load_recording))
                null
            }
            if (file != null) {
                try {
                    val mp = withContext(Dispatchers.IO) {
                        MediaPlayer().apply {
                            setDataSource(file.absolutePath)
                            prepare()
                        }
                    }
                    mp.setOnCompletionListener {
                        playing = false
                        positionMs = 0
                        runCatching { it.seekTo(0) }
                    }
                    player = mp
                    durationMs = mp.duration.coerceAtLeast(0)
                    mp.start()
                    playing = true
                } catch (_: Exception) {
                    // A broken file stays out of the cache so the next try downloads it again.
                    file.delete()
                    failed = str(R.string.calls_recording_failed)
                }
            }
            downloading = false
        }
    }

    val p = player
    when {
        downloading -> Row(verticalAlignment = Alignment.CenterVertically) {
            CircularProgressIndicator(modifier = Modifier.size(20.dp), strokeWidth = 2.dp)
            Spacer(Modifier.size(12.dp))
            Text(str(R.string.calls_downloading))
        }
        p == null -> Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
            failed?.let { Text(it, color = MaterialTheme.colorScheme.error) }
            PrimaryButton(onClick = { start() }) {
                Icon(Icons.Default.PlayArrow, contentDescription = null, modifier = Modifier.size(18.dp))
                Spacer(Modifier.size(8.dp))
                Text(str(R.string.calls_play_recording))
            }
        }
        else -> Column {
            Row(verticalAlignment = Alignment.CenterVertically) {
                FilledIconButton(
                    onClick = {
                        if (playing) {
                            p.pause()
                            playing = false
                        } else {
                            p.start()
                            playing = true
                        }
                    },
                    modifier = Modifier.size(48.dp),
                ) {
                    Icon(
                        if (playing) Icons.Default.Pause else Icons.Default.PlayArrow,
                        contentDescription = if (playing) str(R.string.calls_pause) else str(R.string.calls_play),
                    )
                }
                Spacer(Modifier.size(12.dp))
                Slider(
                    value = if (dragging) dragValue else positionMs.toFloat(),
                    onValueChange = {
                        dragging = true
                        dragValue = it
                    },
                    onValueChangeFinished = {
                        runCatching { p.seekTo(dragValue.toInt()) }
                        positionMs = dragValue.toInt()
                        dragging = false
                    },
                    valueRange = 0f..durationMs.coerceAtLeast(1).toFloat(),
                    modifier = Modifier.weight(1f),
                )
            }
            val shown = if (dragging) dragValue.toInt() else positionMs
            Text(
                formatCallDuration(shown / 1000) + " / " + formatCallDuration(durationMs / 1000),
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.padding(start = 60.dp),
            )
        }
    }
}

/** Reuses a finished download; writes to a temp file first so a cut-off one is never played. */
private suspend fun downloadRecording(context: Context, callId: String): File {
    val safe = callId.replace(Regex("[^A-Za-z0-9_-]"), "_")
    val dir = File(context.cacheDir, "call_recordings").apply { mkdirs() }
    dir.listFiles()?.firstOrNull { it.name.startsWith("$safe.") && it.length() > 0 && !it.name.endsWith(".part") }?.let { return it }
    val body = ApiClient.productApi.recording(callId)
    val ext = when (body.contentType()?.subtype?.lowercase()) {
        "wav", "x-wav", "wave" -> "wav"
        "ogg" -> "ogg"
        "mp4", "m4a", "x-m4a", "aac" -> "m4a"
        else -> "mp3"
    }
    val part = File(dir, "$safe.part")
    body.byteStream().use { input -> part.outputStream().use { input.copyTo(it) } }
    val out = File(dir, "$safe.$ext")
    if (!part.renameTo(out)) {
        part.copyTo(out, overwrite = true)
        part.delete()
    }
    return out
}
