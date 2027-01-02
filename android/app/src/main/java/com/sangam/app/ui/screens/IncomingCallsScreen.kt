package com.sangam.app.ui.screens

import android.content.ActivityNotFoundException
import android.content.Intent
import android.net.Uri
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.Arrangement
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
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.ContentCopy
import androidx.compose.material.icons.filled.Dialpad
import androidx.compose.material.icons.filled.Info
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.ElevatedCard
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.sangam.app.R
import com.sangam.app.network.AgentDto
import com.sangam.app.network.ApiClient
import com.sangam.app.network.ForwardingCodesDto
import com.sangam.app.network.LineCreateRequest
import com.sangam.app.network.LineDto
import com.sangam.app.network.LineUpdateRequest
import com.sangam.app.network.PhoneNumbers
import com.sangam.app.network.isNotDeployedYet
import com.sangam.app.ui.components.BackButton
import com.sangam.app.ui.components.ErrorState
import com.sangam.app.ui.components.FitText
import com.sangam.app.ui.components.PrimaryButton
import com.sangam.app.ui.components.SecondaryButton
import com.sangam.app.ui.components.StatusLabel
import com.sangam.app.ui.components.TertiaryButton
import com.sangam.app.ui.components.displayPhone
import com.sangam.app.ui.components.friendlyError
import com.sangam.app.ui.components.str
import com.sangam.app.util.ServerTime
import kotlinx.coroutines.launch
import retrofit2.HttpException
import java.time.Instant
import java.time.temporal.ChronoUnit

/**
 * Incoming calls by call forwarding: the business keeps its own number and forwards it
 * (when busy, unanswered or unreachable) to the number we give it, where its agent answers.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun IncomingCallsScreen(onBack: () -> Unit, onCreateAgent: () -> Unit) {
    val scope = rememberCoroutineScope()
    val context = LocalContext.current
    val clipboard = LocalClipboardManager.current
    val snackbar = remember { SnackbarHostState() }

    var lines by remember { mutableStateOf<List<LineDto>>(emptyList()) }
    var agents by remember { mutableStateOf<List<AgentDto>>(emptyList()) }
    var loading by remember { mutableStateOf(true) }
    var error by remember { mutableStateOf<String?>(null) }
    var preview by remember { mutableStateOf(false) }
    var adding by remember { mutableStateOf(false) }
    var addBusy by remember { mutableStateOf(false) }
    var expandedId by remember { mutableStateOf<String?>(null) }
    var changeAgentFor by remember { mutableStateOf<LineDto?>(null) }
    var removeFor by remember { mutableStateOf<LineDto?>(null) }
    var busyId by remember { mutableStateOf<String?>(null) }

    suspend fun load() {
        loading = true
        error = null
        var agentsMissing = false
        val realAgents = try {
            ApiClient.productApi.agents()
        } catch (e: Exception) {
            agentsMissing = e.isNotDeployedYet()
            emptyList()
        }
        try {
            lines = ApiClient.productApi.lines()
            preview = false
        } catch (e: Exception) {
            if (e.isNotDeployedYet()) {
                // Keep local edits made on the sample while it stays in preview.
                if (!preview) lines = IncomingPreview.lines()
                preview = true
            } else {
                error = friendlyError(e, str(R.string.calls_action_load_lines))
            }
        }
        agents = if ((preview || agentsMissing) && realAgents.isEmpty()) IncomingPreview.agents else realAgents
        loading = false
    }

    fun replace(updated: LineDto) {
        lines = lines.map { if (it.id == updated.id) updated else it }
    }

    fun update(line: LineDto, body: LineUpdateRequest) {
        if (preview) {
            replace(
                line.copy(
                    agent_id = body.agent_id ?: line.agent_id,
                    label = body.label ?: line.label,
                    enabled = body.enabled ?: line.enabled,
                ),
            )
            return
        }
        busyId = line.id
        scope.launch {
            try {
                replace(ApiClient.productApi.updateLine(line.id, body))
            } catch (e: Exception) {
                snackbar.showSnackbar(friendlyError(e, str(R.string.calls_action_update_line)))
            }
            busyId = null
        }
    }

    fun remove(line: LineDto) {
        if (preview) {
            lines = lines.filterNot { it.id == line.id }
            return
        }
        busyId = line.id
        scope.launch {
            try {
                val resp = ApiClient.productApi.deleteLine(line.id)
                if (!resp.isSuccessful && resp.code() != 404) throw HttpException(resp)
                lines = lines.filterNot { it.id == line.id }
            } catch (e: Exception) {
                snackbar.showSnackbar(friendlyError(e, str(R.string.calls_action_remove_line)))
            }
            busyId = null
        }
    }

    fun create(number: String, label: String?, agentId: String) {
        if (preview) {
            val line = IncomingPreview.newLine(number, label, agentId)
            lines = lines + line
            expandedId = line.id
            adding = false
            return
        }
        addBusy = true
        scope.launch {
            try {
                val line = ApiClient.productApi.createLine(LineCreateRequest(number, agentId, label))
                lines = lines.filterNot { it.id == line.id } + line
                expandedId = line.id
                adding = false
            } catch (e: Exception) {
                snackbar.showSnackbar(friendlyError(e, str(R.string.calls_action_add_line)))
            }
            addBusy = false
        }
    }

    fun dial(code: String) {
        try {
            // "#" ends a URI, so the code must be encoded or the dialer gets only "**67*...".
            context.startActivity(Intent(Intent.ACTION_DIAL, Uri.parse("tel:" + Uri.encode(code))))
        } catch (_: ActivityNotFoundException) {
            scope.launch { snackbar.showSnackbar(str(R.string.calls_no_dialer)) }
        }
    }

    fun copy(code: String) {
        clipboard.setText(AnnotatedString(code))
        scope.launch { snackbar.showSnackbar(str(R.string.calls_copied)) }
    }

    LaunchedEffect(Unit) { load() }
    BackHandler(enabled = adding) { adding = false }

    val inboundAgents = agents.filter { a ->
        !a.id.isNullOrBlank() && (a.direction == "inbound" || a.direction == "both") && a.status != "archived"
    }

    fun agentName(id: String?): String =
        agents.firstOrNull { it.id == id }?.name?.takeIf { it.isNotBlank() }
            ?: IncomingPreview.agents.firstOrNull { it.id == id }?.name
            ?: str(R.string.calls_agent_unknown)

    Scaffold(
        topBar = {
            TopAppBar(
                title = { FitText(str(R.string.calls_incoming_title)) },
                navigationIcon = { BackButton(onBack) },
                actions = {
                    IconButton(onClick = { scope.launch { load() } }) {
                        Icon(Icons.Default.Refresh, contentDescription = str(R.string.calls_refresh))
                    }
                },
            )
        },
        snackbarHost = { SnackbarHost(snackbar) },
    ) { padding ->
        LazyColumn(
            modifier = Modifier.fillMaxSize().padding(padding),
            contentPadding = PaddingValues(16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            if (preview) item { CallsPreviewBanner() }
            item {
                ElevatedCard(modifier = Modifier.fillMaxWidth()) {
                    Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        Text(str(R.string.calls_intro_title), style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
                        Text(
                            str(R.string.calls_intro_body),
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                        if (!adding && error == null && !loading) {
                            PrimaryButton(onClick = { adding = true }) {
                                Icon(Icons.Default.Add, contentDescription = null, modifier = Modifier.size(18.dp))
                                Spacer(Modifier.size(8.dp))
                                Text(str(R.string.calls_add_line))
                            }
                        }
                    }
                }
            }
            if (loading) item { LinearProgressIndicator(modifier = Modifier.fillMaxWidth()) }
            val err = error
            if (err != null && !loading) {
                item { ErrorState(err, onRetry = { scope.launch { load() } }) }
            }
            if (adding) {
                item {
                    AddLineForm(
                        agents = inboundAgents,
                        busy = addBusy,
                        onCancel = { adding = false },
                        onCreateAgent = onCreateAgent,
                        onSubmit = { number, label, agentId -> create(number, label, agentId) },
                    )
                }
            }
            if (err == null && !loading) {
                if (lines.isEmpty() && !adding) {
                    item {
                        Text(
                            str(R.string.calls_no_lines),
                            style = MaterialTheme.typography.bodyLarge,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            modifier = Modifier.padding(vertical = 8.dp),
                        )
                    }
                } else if (lines.isNotEmpty()) {
                    item { Text(str(R.string.calls_your_numbers), style = MaterialTheme.typography.titleMedium) }
                }
            }
            items(lines, key = { it.id }) { line ->
                LineCard(
                    line = line,
                    agentName = agentName(line.agent_id),
                    busy = busyId == line.id,
                    expanded = expandedId == line.id,
                    preview = preview,
                    onToggle = { on -> update(line, LineUpdateRequest(enabled = on)) },
                    onToggleCodes = { expandedId = if (expandedId == line.id) null else line.id },
                    onChangeAgent = { changeAgentFor = line },
                    onRemove = { removeFor = line },
                    onDial = { dial(it) },
                    onCopy = { copy(it) },
                )
            }
            item { Spacer(Modifier.height(24.dp)) }
        }
    }

    changeAgentFor?.let { line ->
        ChangeAgentDialog(
            agents = inboundAgents,
            current = line.agent_id,
            onDismiss = { changeAgentFor = null },
            onCreateAgent = {
                changeAgentFor = null
                onCreateAgent()
            },
            onSave = { id ->
                changeAgentFor = null
                if (id != line.agent_id) update(line, LineUpdateRequest(agent_id = id))
            },
        )
    }

    removeFor?.let { line ->
        AlertDialog(
            onDismissRequest = { removeFor = null },
            title = { Text(str(R.string.calls_remove_title)) },
            text = { Text(str(R.string.calls_remove_body, displayPhone(line.business_number))) },
            confirmButton = {
                TertiaryButton(onClick = {
                    removeFor = null
                    remove(line)
                }) { Text(str(R.string.calls_remove), color = MaterialTheme.colorScheme.error) }
            },
            dismissButton = {
                TertiaryButton(onClick = { removeFor = null }) { Text(str(R.string.calls_cancel)) }
            },
        )
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun LineCard(
    line: LineDto,
    agentName: String,
    busy: Boolean,
    expanded: Boolean,
    preview: Boolean,
    onToggle: (Boolean) -> Unit,
    onToggleCodes: () -> Unit,
    onChangeAgent: () -> Unit,
    onRemove: () -> Unit,
    onDial: (String) -> Unit,
    onCopy: (String) -> Unit,
) {
    ElevatedCard(modifier = Modifier.fillMaxWidth()) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text(
                        displayPhone(line.business_number),
                        style = MaterialTheme.typography.titleMedium,
                        fontWeight = FontWeight.Bold,
                    )
                    line.label?.takeIf { it.isNotBlank() }?.let {
                        Text(it, style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                }
                val switchLabel = if (line.enabled) str(R.string.calls_line_on) else str(R.string.calls_line_off)
                Switch(
                    checked = line.enabled,
                    onCheckedChange = onToggle,
                    enabled = !busy,
                    modifier = Modifier.semantics { contentDescription = switchLabel },
                )
            }
            FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                LineStatusLabel(line)
            }
            Text(str(R.string.calls_answered_by, agentName), style = MaterialTheme.typography.bodyMedium)
            Text(
                str(
                    R.string.calls_last_call,
                    ServerTime.label(line.last_call_at).ifBlank { str(R.string.calls_no_calls_yet) },
                ),
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            if (busy) LinearProgressIndicator(modifier = Modifier.fillMaxWidth())
            FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                SecondaryButton(onClick = onToggleCodes) {
                    Icon(Icons.Default.Dialpad, contentDescription = null, modifier = Modifier.size(18.dp))
                    Spacer(Modifier.size(8.dp))
                    Text(if (expanded) str(R.string.calls_hide_codes) else str(R.string.calls_show_codes))
                }
                TertiaryButton(onClick = onChangeAgent, enabled = !busy) { Text(str(R.string.calls_change_agent)) }
                TertiaryButton(onClick = onRemove, enabled = !busy) {
                    Text(str(R.string.calls_remove), color = MaterialTheme.colorScheme.error)
                }
            }
            if (expanded) {
                HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
                ForwardingSetup(line, preview, onDial, onCopy, onDone = onToggleCodes)
            }
        }
    }
}

@Composable
private fun LineStatusLabel(line: LineDto) {
    val scheme = MaterialTheme.colorScheme
    when {
        !line.enabled -> StatusLabel(str(R.string.calls_status_off), container = scheme.surfaceContainerHighest, content = scheme.onSurfaceVariant)
        line.status == "active" -> StatusLabel(str(R.string.calls_status_active))
        line.status == "error" -> StatusLabel(str(R.string.calls_status_error), container = scheme.errorContainer, content = scheme.onErrorContainer)
        else -> StatusLabel(str(R.string.calls_status_waiting), container = scheme.tertiaryContainer, content = scheme.onTertiaryContainer)
    }
}

/** Server codes first; any it left out are the standard GSM ones for the forward-to number. */
private fun forwardingCodes(line: LineDto): ForwardingCodesDto? {
    val n = line.forward_to_number?.filter { it.isDigit() || it == '+' }?.takeIf { it.isNotBlank() }
    val c = line.forwarding_codes
    val codes = ForwardingCodesDto(
        all = c?.all?.takeIf { it.isNotBlank() } ?: n?.let { "**21*$it#" },
        busy = c?.busy?.takeIf { it.isNotBlank() } ?: n?.let { "**67*$it#" },
        no_answer = c?.no_answer?.takeIf { it.isNotBlank() } ?: n?.let { "**61*$it#" },
        unreachable = c?.unreachable?.takeIf { it.isNotBlank() } ?: n?.let { "**62*$it#" },
        cancel = c?.cancel?.takeIf { it.isNotBlank() } ?: "##002#",
    )
    return if (codes.busy == null && codes.no_answer == null && codes.unreachable == null && codes.all == null) null else codes
}

@Composable
private fun ForwardingSetup(
    line: LineDto,
    preview: Boolean,
    onDial: (String) -> Unit,
    onCopy: (String) -> Unit,
    onDone: () -> Unit,
) {
    val codes = forwardingCodes(line)
    Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
        Text(str(R.string.calls_setup_title), style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
        if (codes == null) {
            Text(str(R.string.calls_codes_not_ready), style = MaterialTheme.typography.bodyMedium)
            return@Column
        }
        Text(str(R.string.calls_setup_body), style = MaterialTheme.typography.bodyMedium)
        line.forward_to_number?.takeIf { it.isNotBlank() }?.let {
            Text(str(R.string.calls_forward_to, displayPhone(it)), style = MaterialTheme.typography.bodyMedium, fontWeight = FontWeight.Bold)
        }
        if (preview) {
            Text(str(R.string.calls_dial_off_preview), style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }

        Text(str(R.string.calls_recommended), style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
        Text(str(R.string.calls_recommended_body), style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        codes.busy?.let { CodeRow(str(R.string.calls_code_busy), it, preview, onDial, onCopy) }
        codes.no_answer?.let { CodeRow(str(R.string.calls_code_no_answer), it, preview, onDial, onCopy) }
        codes.unreachable?.let { CodeRow(str(R.string.calls_code_unreachable), it, preview, onDial, onCopy) }

        codes.all?.let {
            HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
            Text(str(R.string.calls_code_all), style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
            Text(str(R.string.calls_all_body), style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            CodeRow(null, it, preview, onDial, onCopy)
        }

        codes.cancel?.let {
            HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
            Text(str(R.string.calls_turn_off_title), style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
            Text(str(R.string.calls_turn_off_body), style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            CodeRow(null, it, preview, onDial, onCopy)
        }

        Surface(
            color = MaterialTheme.colorScheme.surfaceContainerHigh,
            shape = MaterialTheme.shapes.medium,
            modifier = Modifier.fillMaxWidth(),
        ) {
            Row(Modifier.padding(12.dp), verticalAlignment = Alignment.Top) {
                Icon(Icons.Default.Info, contentDescription = null, tint = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.size(20.dp))
                Spacer(Modifier.size(8.dp))
                Text(str(R.string.calls_landline_note), style = MaterialTheme.typography.bodySmall)
            }
        }
        PrimaryButton(onClick = onDone, modifier = Modifier.fillMaxWidth()) { Text(str(R.string.calls_done)) }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun CodeRow(title: String?, code: String, preview: Boolean, onDial: (String) -> Unit, onCopy: (String) -> Unit) {
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        title?.let { Text(it, style = MaterialTheme.typography.bodyMedium) }
        FlowRow(
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            Text(
                code,
                style = MaterialTheme.typography.titleMedium,
                fontFamily = FontFamily.Monospace,
                modifier = Modifier.align(Alignment.CenterVertically),
            )
            SecondaryButton(onClick = { onDial(code) }, enabled = !preview) {
                Icon(Icons.Default.Dialpad, contentDescription = null, modifier = Modifier.size(18.dp))
                Spacer(Modifier.size(6.dp))
                Text(str(R.string.calls_dial))
            }
            TertiaryButton(onClick = { onCopy(code) }) {
                Icon(Icons.Default.ContentCopy, contentDescription = null, modifier = Modifier.size(18.dp))
                Spacer(Modifier.size(6.dp))
                Text(str(R.string.calls_copy))
            }
        }
    }
}

@Composable
private fun AddLineForm(
    agents: List<AgentDto>,
    busy: Boolean,
    onCancel: () -> Unit,
    onCreateAgent: () -> Unit,
    onSubmit: (number: String, label: String?, agentId: String) -> Unit,
) {
    var number by remember { mutableStateOf("") }
    var label by remember { mutableStateOf("") }
    var agentId by remember(agents) { mutableStateOf(agents.firstOrNull()?.id) }
    var touched by remember { mutableStateOf(false) }
    val e164 = PhoneNumbers.toE164(number)?.takeIf { it.startsWith("+91") }
    val showError = (touched || number.count { it.isDigit() } >= 10) && number.isNotBlank() && e164 == null

    ElevatedCard(modifier = Modifier.fillMaxWidth()) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            Text(str(R.string.calls_add_title), style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
            OutlinedTextField(
                value = number,
                onValueChange = { v ->
                    number = v.filter { it.isDigit() || it == ' ' || it == '+' || it == '-' }.take(18)
                },
                label = { Text(str(R.string.calls_field_number)) },
                prefix = { Text("+91 ") },
                supportingText = {
                    Text(if (showError) str(R.string.calls_field_number_invalid) else str(R.string.calls_field_number_hint))
                },
                isError = showError,
                singleLine = true,
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Phone),
                modifier = Modifier.fillMaxWidth(),
            )
            OutlinedTextField(
                value = label,
                onValueChange = { label = it.take(40) },
                label = { Text(str(R.string.calls_field_label)) },
                placeholder = { Text(str(R.string.calls_field_label_hint)) },
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
            )
            Text(str(R.string.calls_pick_agent), style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold)
            if (agents.isEmpty()) {
                Text(str(R.string.calls_no_inbound_agents), style = MaterialTheme.typography.bodyMedium)
                PrimaryButton(onClick = onCreateAgent) { Text(str(R.string.calls_create_agent)) }
            } else {
                agents.forEach { a ->
                    AgentChoiceRow(a, selected = a.id == agentId, onSelect = { agentId = a.id })
                }
            }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                val id = agentId
                PrimaryButton(
                    onClick = {
                        touched = true
                        if (e164 != null && id != null) onSubmit(e164, label.trim().ifBlank { null }, id)
                    },
                    enabled = !busy && agents.isNotEmpty() && id != null && number.isNotBlank(),
                ) { Text(if (busy) str(R.string.calls_adding) else str(R.string.calls_add_action)) }
                TertiaryButton(onClick = onCancel, enabled = !busy) { Text(str(R.string.calls_cancel)) }
            }
        }
    }
}

@Composable
private fun AgentChoiceRow(agent: AgentDto, selected: Boolean, onSelect: () -> Unit) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .selectable(selected = selected, onClick = onSelect, role = Role.RadioButton)
            .padding(vertical = 6.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        RadioButton(selected = selected, onClick = null)
        Spacer(Modifier.size(12.dp))
        Column(Modifier.weight(1f)) {
            Text(agent.name.ifBlank { str(R.string.calls_agent_unknown) }, style = MaterialTheme.typography.bodyLarge)
            Text(
                if (agent.direction == "both") str(R.string.calls_direction_both) else str(R.string.calls_direction_inbound),
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}

@Composable
private fun ChangeAgentDialog(
    agents: List<AgentDto>,
    current: String?,
    onDismiss: () -> Unit,
    onCreateAgent: () -> Unit,
    onSave: (String) -> Unit,
) {
    var picked by remember { mutableStateOf(current?.takeIf { id -> agents.any { it.id == id } } ?: agents.firstOrNull()?.id) }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(str(R.string.calls_pick_agent_title)) },
        text = {
            Column(Modifier.verticalScroll(rememberScrollState())) {
                if (agents.isEmpty()) {
                    Text(str(R.string.calls_no_inbound_agents))
                    Spacer(Modifier.height(12.dp))
                    PrimaryButton(onClick = onCreateAgent) { Text(str(R.string.calls_create_agent)) }
                } else {
                    agents.forEach { a -> AgentChoiceRow(a, selected = a.id == picked, onSelect = { picked = a.id }) }
                }
            }
        },
        confirmButton = {
            val id = picked
            TertiaryButton(onClick = { if (id != null) onSave(id) }, enabled = id != null) { Text(str(R.string.calls_save)) }
        },
        dismissButton = { TertiaryButton(onClick = onDismiss) { Text(str(R.string.calls_cancel)) } },
    )
}

/** Sample line and agents shown while the lines routes are not deployed. */
private object IncomingPreview {
    /** Placeholder forward-to number; dialling codes is switched off in preview. */
    const val FORWARD_TO = "+918047180000"

    val agents: List<AgentDto> = listOf(
        AgentDto(id = CallsPreview.AGENT_ID, name = CallsPreview.AGENT_NAME, language = "hi", direction = "inbound", status = "live"),
        AgentDto(id = "sample-agent-orders", name = "Order taker", language = "hi", direction = "both", status = "live"),
        AgentDto(id = "sample-agent-reminders", name = "Payment reminders", language = "hi", direction = "outbound", status = "live"),
    )

    private fun codes(n: String) = ForwardingCodesDto(
        all = "**21*$n#",
        busy = "**67*$n#",
        no_answer = "**61*$n#",
        unreachable = "**62*$n#",
        cancel = "##002#",
    )

    fun lines(): List<LineDto> = listOf(
        LineDto(
            id = "sample-line-1",
            business_number = "+919876543210",
            forward_to_number = FORWARD_TO,
            label = "Shop phone",
            agent_id = CallsPreview.AGENT_ID,
            enabled = true,
            status = "active",
            last_call_at = Instant.now().minus(18, ChronoUnit.MINUTES).toString(),
            forwarding_codes = codes(FORWARD_TO),
        ),
    )

    fun newLine(number: String, label: String?, agentId: String) = LineDto(
        id = "sample-line-" + System.currentTimeMillis(),
        business_number = number,
        forward_to_number = FORWARD_TO,
        label = label,
        agent_id = agentId,
        enabled = true,
        status = "waiting_for_forwarding",
        last_call_at = null,
        forwarding_codes = codes(FORWARD_TO),
    )
}
