package com.sangam.app.ui.screens

import android.Manifest
import android.content.pm.PackageManager
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.Send
import androidx.compose.material.icons.filled.CallEnd
import androidx.compose.material.icons.filled.Keyboard
import androidx.compose.material.icons.filled.Mic
import androidx.compose.material.icons.filled.MicOff
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import com.sangam.app.R
import com.sangam.app.network.AgentChatRequest
import com.sangam.app.network.AgentChatTurnDto
import com.sangam.app.network.AgentDto
import com.sangam.app.network.AgentTestLine
import com.sangam.app.network.AgentTestSession
import com.sangam.app.network.AgentTestState
import com.sangam.app.network.ApiClient
import com.sangam.app.network.isNotDeployedYet
import com.sangam.app.ui.components.BackButton
import com.sangam.app.ui.components.FitText
import com.sangam.app.ui.components.SecondaryButton
import com.sangam.app.ui.components.TertiaryButton
import com.sangam.app.ui.components.friendlyError
import com.sangam.app.ui.components.humanize
import com.sangam.app.ui.components.str
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

/**
 * Talk to a builder agent through the phone's microphone, the way a caller would, over
 * `WS /agents/{id}/test`. If the voice test cannot start, the owner can test by typing.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun AgentTestScreen(agentId: String, onBack: () -> Unit) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()

    var agent by remember { mutableStateOf<AgentDto?>(null) }
    var preview by remember { mutableStateOf(agentId.startsWith("preview-")) }
    var typing by remember { mutableStateOf(false) }
    var micError by remember { mutableStateOf<String?>(null) }

    LaunchedEffect(agentId) {
        if (preview) {
            agent = AgentPreview.find(agentId)
            return@LaunchedEffect
        }
        try {
            agent = ApiClient.productApi.agent(agentId).normalized()
        } catch (e: Exception) {
            if (e.isNotDeployedYet()) {
                preview = true
                agent = AgentPreview.find(agentId)
            }
            // Any other error: the title stays generic; the test itself reports problems.
        }
    }

    val session = remember(agentId) { AgentTestSession(agentId) }
    DisposableEffect(session) { onDispose { session.release() } }
    val state by session.state.collectAsState()
    val transcript by session.transcript.collectAsState()
    val muted by session.muted.collectAsState()
    val chat = remember(agentId) { AgentChatController(agentId) { agent } }

    // Preview mode: a scripted conversation, shown line by line, with no sound.
    var simLines by remember { mutableStateOf<List<AgentTestLine>>(emptyList()) }
    var simRunning by remember { mutableStateOf(false) }
    var simEnded by remember { mutableStateOf(false) }
    var simJob by remember { mutableStateOf<Job?>(null) }

    fun startVoice() {
        micError = null
        if (preview) {
            simJob?.cancel()
            simLines = emptyList()
            simEnded = false
            simRunning = true
            simJob = scope.launch {
                for ((role, text) in AgentPreview.scriptedConversation(agent)) {
                    delay(1500)
                    simLines = simLines + AgentTestLine(role, text)
                }
                delay(800)
                simRunning = false
                simEnded = true
            }
            return
        }
        session.start()
    }

    fun hangUp() {
        if (preview) {
            simJob?.cancel()
            simRunning = false
            simEnded = true
        } else {
            session.stop()
        }
    }

    val micPermission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        if (granted) startVoice() else micError = str(R.string.agents_test_mic_needed)
    }

    fun onMicTap() {
        if (preview) {
            startVoice()
            return
        }
        val granted = ContextCompat.checkSelfPermission(context, Manifest.permission.RECORD_AUDIO) ==
            PackageManager.PERMISSION_GRANTED
        if (granted) startVoice() else micPermission.launch(Manifest.permission.RECORD_AUDIO)
    }

    val live = if (preview) simRunning else state is AgentTestState.Live || state is AgentTestState.Connecting
    val connecting = !preview && state is AgentTestState.Connecting
    val lines = if (preview) simLines else transcript

    Scaffold(
        topBar = {
            TopAppBar(
                title = { FitText(agent?.name?.takeIf { it.isNotBlank() } ?: str(R.string.agents_test_title)) },
                navigationIcon = { BackButton(onBack) },
                actions = {
                    IconButton(onClick = {
                        if (!typing && live) hangUp()
                        typing = !typing
                    }) {
                        if (typing) {
                            Icon(Icons.Default.Mic, contentDescription = str(R.string.agents_test_by_voice))
                        } else {
                            Icon(Icons.Default.Keyboard, contentDescription = str(R.string.agents_test_by_typing))
                        }
                    }
                },
            )
        },
    ) { padding ->
        Column(modifier = Modifier.fillMaxSize().padding(padding)) {
            if (preview) {
                AgentPreviewBanner(modifier = Modifier.padding(start = 16.dp, end = 16.dp, top = 8.dp))
            }
            if (typing) {
                AgentTypingTest(chat = chat, modifier = Modifier.weight(1f))
                return@Column
            }

            val listState = rememberLazyListState()
            LaunchedEffect(lines.size) {
                if (lines.isNotEmpty()) listState.animateScrollToItem(lines.size - 1)
            }
            LazyColumn(
                state = listState,
                modifier = Modifier.weight(1f).fillMaxWidth(),
                contentPadding = PaddingValues(16.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                if (preview) {
                    item {
                        Text(
                            str(R.string.agents_test_preview_voice),
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
                if (lines.isEmpty()) {
                    item {
                        Text(
                            str(R.string.agents_test_empty),
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            textAlign = TextAlign.Center,
                            modifier = Modifier.fillMaxWidth().padding(top = 24.dp),
                        )
                    }
                }
                items(lines) { line ->
                    AgentChatBubble(AgentChatLine(if (line.role == "agent") "agent" else "caller", line.text))
                }
            }

            // Controls
            Column(
                modifier = Modifier.fillMaxWidth().padding(16.dp),
                horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                val failed = state as? AgentTestState.Failed
                val status = when {
                    micError != null -> micError!!
                    preview && simRunning -> str(R.string.agents_test_live)
                    preview && simEnded -> str(R.string.agents_test_ended)
                    preview -> str(R.string.agents_test_tap_to_start)
                    failed != null -> failed.message
                    state is AgentTestState.Connecting -> str(R.string.agents_test_connecting)
                    state is AgentTestState.Live -> str(R.string.agents_test_live)
                    state is AgentTestState.Ended -> str(R.string.agents_test_ended)
                    else -> str(R.string.agents_test_tap_to_start)
                }
                Text(
                    status,
                    style = MaterialTheme.typography.bodyLarge,
                    textAlign = TextAlign.Center,
                    color = if (failed != null || micError != null) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurface,
                    modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                )
                Surface(
                    onClick = { if (live) hangUp() else onMicTap() },
                    shape = CircleShape,
                    color = if (live) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.primary,
                    contentColor = if (live) MaterialTheme.colorScheme.onError else MaterialTheme.colorScheme.onPrimary,
                    modifier = Modifier.size(88.dp),
                ) {
                    Box(contentAlignment = Alignment.Center) {
                        if (connecting) {
                            CircularProgressIndicator(color = MaterialTheme.colorScheme.onError, modifier = Modifier.size(36.dp))
                        } else if (live) {
                            Icon(Icons.Default.CallEnd, contentDescription = str(R.string.agents_test_hang_up), modifier = Modifier.size(40.dp))
                        } else {
                            Icon(Icons.Default.Mic, contentDescription = str(R.string.agents_test_start), modifier = Modifier.size(40.dp))
                        }
                    }
                }
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                    if (live && !preview) {
                        SecondaryButton(onClick = { session.setMuted(!muted) }) {
                            Icon(if (muted) Icons.Default.Mic else Icons.Default.MicOff, contentDescription = null)
                            Spacer(Modifier.width(8.dp))
                            Text(if (muted) str(R.string.agents_test_unmute) else str(R.string.agents_test_mute))
                        }
                    }
                    if (!live) {
                        val highlight = failed != null
                        if (highlight) {
                            SecondaryButton(onClick = { typing = true }) {
                                Icon(Icons.Default.Keyboard, contentDescription = null)
                                Spacer(Modifier.width(8.dp))
                                Text(str(R.string.agents_test_by_typing))
                            }
                        } else {
                            TertiaryButton(onClick = { typing = true }) {
                                Text(str(R.string.agents_test_by_typing))
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun AgentTypingTest(chat: AgentChatController, modifier: Modifier = Modifier) {
    val scope = rememberCoroutineScope()
    val listState = rememberLazyListState()
    LaunchedEffect(chat.lines.size) {
        if (chat.lines.isNotEmpty()) listState.animateScrollToItem(chat.lines.size - 1)
    }
    Column(modifier = modifier.fillMaxWidth()) {
        LazyColumn(
            state = listState,
            modifier = Modifier.weight(1f).fillMaxWidth(),
            contentPadding = PaddingValues(16.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            item {
                Text(
                    str(R.string.agents_chat_help),
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            items(chat.lines) { AgentChatBubble(it) }
            chat.error?.let { msg ->
                item { Text(msg, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodyMedium) }
            }
            if (chat.lines.isNotEmpty()) {
                item {
                    TertiaryButton(onClick = { chat.reset() }) { Text(str(R.string.agents_chat_restart)) }
                }
            }
        }
        AgentChatInput(
            busy = chat.busy,
            onSend = { text, done -> scope.launch { done(chat.send(text)) } },
            modifier = Modifier.padding(16.dp),
        )
    }
}

// ---- Text test, shared with the builder's step 3 -------------------------------------

/** role: caller, agent, tool (what the agent did) or note (what would happen on a call). */
internal data class AgentChatLine(val role: String, val text: String)

/**
 * The quick text test through `POST /agents/{id}/test/chat`. When the route is not deployed
 * (or the agent is a preview sample), the replies come from [AgentPreview].
 */
internal class AgentChatController(private val agentId: String, private val agent: () -> AgentDto?) {
    val lines = mutableStateListOf<AgentChatLine>()
    var busy by mutableStateOf(false)
        private set
    var error by mutableStateOf<String?>(null)
        private set

    fun reset() {
        lines.clear()
        error = null
    }

    /** True when the message went through, so the input can be cleared. */
    suspend fun send(text: String): Boolean {
        val clean = text.trim()
        if (clean.isEmpty() || busy) return false
        val history = lines.filter { it.role == "caller" || it.role == "agent" }.map { AgentChatTurnDto(it.role, it.text) }
        lines.add(AgentChatLine("caller", clean))
        busy = true
        error = null
        val reply = try {
            if (agentId.startsWith("preview-")) {
                delay(600)
                AgentPreview.chatReply(agent(), history, clean)
            } else {
                ApiClient.productApi.testChat(agentId, AgentChatRequest(history, clean))
            }
        } catch (e: Exception) {
            if (e.isNotDeployedYet()) {
                AgentPreview.chatReply(agent(), history, clean)
            } else {
                lines.removeAt(lines.lastIndex)
                error = friendlyError(e, str(R.string.agents_chat_action))
                busy = false
                return false
            }
        }
        reply.tool_calls.orEmpty().forEach { call ->
            val result = call.result?.toString().orEmpty().take(80)
            lines.add(AgentChatLine("tool", str(R.string.agents_tool_line, humanize(call.name ?: "tool"), result)))
        }
        reply.reply?.takeIf { it.isNotBlank() }?.let { lines.add(AgentChatLine("agent", it.trim())) }
        when (reply.action) {
            "transfer" -> lines.add(AgentChatLine("note", str(R.string.agents_action_transfer)))
            "end" -> lines.add(AgentChatLine("note", str(R.string.agents_action_end)))
        }
        busy = false
        return true
    }
}

@Composable
internal fun AgentChatBubble(line: AgentChatLine) {
    when (line.role) {
        "tool" -> Text(
            line.text,
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            modifier = Modifier.fillMaxWidth().padding(horizontal = 8.dp),
        )
        "note" -> Text(
            line.text,
            style = MaterialTheme.typography.bodySmall,
            fontStyle = FontStyle.Italic,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            textAlign = TextAlign.Center,
            modifier = Modifier.fillMaxWidth().padding(horizontal = 8.dp),
        )
        else -> {
            val mine = line.role == "caller"
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = if (mine) Arrangement.End else Arrangement.Start,
            ) {
                Surface(
                    shape = RoundedCornerShape(16.dp),
                    color = if (mine) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.surfaceVariant,
                    contentColor = if (mine) MaterialTheme.colorScheme.onPrimary else MaterialTheme.colorScheme.onSurface,
                    modifier = Modifier.widthIn(max = 300.dp),
                ) {
                    Column(modifier = Modifier.padding(horizontal = 12.dp, vertical = 8.dp)) {
                        Text(
                            if (mine) str(R.string.agents_chat_you) else str(R.string.agents_chat_agent),
                            style = MaterialTheme.typography.labelSmall,
                        )
                        Text(line.text, style = MaterialTheme.typography.bodyMedium)
                    }
                }
            }
        }
    }
}

/** onSend gets the text and a callback that says whether it was sent (then the box is cleared). */
@Composable
internal fun AgentChatInput(busy: Boolean, onSend: (String, (Boolean) -> Unit) -> Unit, modifier: Modifier = Modifier) {
    var text by remember { mutableStateOf("") }
    Row(modifier = modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        OutlinedTextField(
            value = text,
            onValueChange = { text = it },
            placeholder = { Text(str(R.string.agents_chat_hint)) },
            modifier = Modifier.weight(1f),
            maxLines = 4,
        )
        Spacer(Modifier.width(8.dp))
        if (busy) {
            CircularProgressIndicator(modifier = Modifier.size(32.dp).padding(4.dp))
        } else {
            IconButton(
                onClick = {
                    val sent = text
                    onSend(sent) { ok -> if (ok && text == sent) text = "" }
                },
                enabled = text.isNotBlank(),
            ) {
                Icon(Icons.AutoMirrored.Filled.Send, contentDescription = str(R.string.agents_chat_send))
            }
        }
    }
}
