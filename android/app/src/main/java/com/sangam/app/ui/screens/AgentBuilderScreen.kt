package com.sangam.app.ui.screens

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyListScope
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Delete
import androidx.compose.material.icons.filled.Mic
import androidx.compose.material.icons.filled.MoreVert
import androidx.compose.material.icons.filled.Phone
import androidx.compose.material.icons.filled.RecordVoiceOver
import androidx.compose.material.icons.filled.Warning
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.sangam.app.R
import com.sangam.app.network.AgentDraftRequest
import com.sangam.app.network.AgentDto
import com.sangam.app.network.AgentFactDto
import com.sangam.app.network.AgentTemplateDto
import com.sangam.app.network.ApiClient
import com.sangam.app.network.CallMeRequest
import com.sangam.app.network.VerifyPhoneRequest
import com.sangam.app.network.ConnectorDto
import com.sangam.app.network.PhoneNumbers
import com.sangam.app.network.firstLineSaysAi
import com.sangam.app.network.isNotDeployedYet
import com.sangam.app.network.serverDetail
import com.sangam.app.ui.components.BackButton
import com.sangam.app.ui.components.ErrorState
import com.sangam.app.ui.components.FitText
import com.sangam.app.ui.components.PrimaryButton
import com.sangam.app.ui.components.SecondaryButton
import com.sangam.app.ui.components.TertiaryButton
import com.sangam.app.ui.components.VoicePickerDialog
import com.sangam.app.ui.components.displayPhone
import com.sangam.app.ui.components.friendlyError
import com.sangam.app.ui.components.humanize
import com.sangam.app.ui.components.str
import kotlinx.coroutines.launch
import retrofit2.HttpException

/**
 * Saving a new agent hands over to the navigation's edit route (a fresh builder). This
 * tells that builder to open on "Test and go live", where the owner was heading.
 */
internal object AgentBuilderHints {
    @Volatile
    var openTestStepFor: String? = null
}

private const val STEP_DESCRIBE = 0
private const val STEP_REVIEW = 1
private const val STEP_TEST = 2

/**
 * The 3-step agent builder: describe the business and let the AI write the agent, review
 * and edit what it wrote, then test it (in the app, on the owner's phone, or by typing)
 * and go live. A null [agentId] starts a new agent.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun AgentBuilderScreen(agentId: String?, onBack: () -> Unit, onSaved: (String) -> Unit, onTest: (String) -> Unit) {
    val scope = rememberCoroutineScope()

    var savedId by remember(agentId) { mutableStateOf(agentId) }
    var form by remember(agentId) { mutableStateOf(AgentDto()) }
    var step by remember(agentId) {
        mutableIntStateOf(
            when {
                agentId == null -> STEP_DESCRIBE
                AgentBuilderHints.openTestStepFor == agentId -> STEP_TEST
                else -> STEP_REVIEW
            }
        )
    }
    var loading by remember(agentId) { mutableStateOf(true) }
    var loadError by remember { mutableStateOf<String?>(null) }
    var preview by remember(agentId) { mutableStateOf(agentId?.startsWith("preview-") == true) }
    var dirty by remember { mutableStateOf(false) }
    var templates by remember { mutableStateOf<List<AgentTemplateDto>>(emptyList()) }
    var connectors by remember { mutableStateOf<List<ConnectorDto>?>(null) }
    var description by remember { mutableStateOf("") }
    var businessName by remember { mutableStateOf<String?>(null) }
    var ownerPhone by remember { mutableStateOf("") }
    var voiceName by remember { mutableStateOf<String?>(null) }
    var transferText by remember { mutableStateOf("") }

    var drafting by remember { mutableStateOf(false) }
    var saving by remember { mutableStateOf(false) }
    var publishing by remember { mutableStateOf(false) }
    var message by remember { mutableStateOf<String?>(null) }
    var info by remember { mutableStateOf<String?>(null) }

    var showMenu by remember { mutableStateOf(false) }
    var showDelete by remember { mutableStateOf(false) }
    var showCallMe by remember { mutableStateOf(false) }
    var codePhone by remember { mutableStateOf<String?>(null) }
    var showVoicePicker by remember { mutableStateOf(false) }

    // Kept here, not in the list item, so the test chat survives scrolling.
    val chat = remember(savedId) { savedId?.let { id -> AgentChatController(id) { form } } }

    fun edit(change: (AgentDto) -> AgentDto) {
        form = change(form)
        dirty = true
    }

    suspend fun resolveVoiceName() {
        val id = form.voice_id ?: run { voiceName = null; return }
        voiceName = runCatching {
            ApiClient.productApi.voices(form.language).orEmpty().firstOrNull { it.id == id }?.name
        }.getOrNull()
    }

    suspend fun load() {
        loading = true
        loadError = null
        if (AgentBuilderHints.openTestStepFor == agentId) AgentBuilderHints.openTestStepFor = null
        templates = runCatching { ApiClient.productApi.agentTemplates().orEmpty() }.getOrDefault(emptyList())
            .ifEmpty { fallbackAgentTemplates() }
        val business = runCatching { ApiClient.onboardingApi.getMyBusiness() }.getOrNull()
        businessName = (business?.get("name") ?: business?.get("business_name")) as? String
        ownerPhone = listOf("owner_phone", "phone", "contact_phone")
            .firstNotNullOfOrNull { business?.get(it) as? String }
            ?.let(::displayPhone).orEmpty()

        if (agentId == null) {
            val language = agentCodeFromBusiness(business?.get("primary_language") as? String) ?: "hi"
            form = AgentDto(language = language, direction = "inbound", template = "receptionist")
        } else {
            val loaded: AgentDto? = if (preview) {
                AgentPreview.find(agentId)
            } else {
                try {
                    ApiClient.productApi.agent(agentId)
                } catch (e: Exception) {
                    if (e.isNotDeployedYet()) {
                        preview = true
                        AgentPreview.find(agentId)
                    } else {
                        loadError = friendlyError(e, str(R.string.agents_load_one_action))
                        loading = false
                        return
                    }
                }
            }
            if (loaded == null) {
                loadError = str(R.string.could_not_it_may_have_been, str(R.string.agents_load_one_action))
                loading = false
                return
            }
            form = loaded.normalized()
            transferText = displayPhone(form.transfer_number)
        }
        dirty = false
        loading = false

        connectors = if (preview) {
            AgentPreview.connectors()
        } else {
            try {
                ApiClient.productApi.connectors().orEmpty()
            } catch (e: Exception) {
                if (e.isNotDeployedYet()) AgentPreview.connectors() else emptyList()
            }
        }
        resolveVoiceName()
    }

    LaunchedEffect(agentId) { load() }

    /** Validates, then POSTs a new agent or PATCHes this one. Returns the agent id. */
    suspend fun save(): String? {
        message = null
        info = null
        if (form.name.isBlank() || form.instructions.isBlank()) {
            message = str(R.string.agents_name_required)
            step = STEP_REVIEW
            return null
        }
        val rawTransfer = transferText.trim()
        val transfer = if (rawTransfer.isEmpty() || rawTransfer == "+91") {
            null
        } else {
            PhoneNumbers.toE164(rawTransfer) ?: run {
                message = str(R.string.agents_transfer_invalid)
                step = STEP_REVIEW
                return null
            }
        }
        val body = form.copy(
            id = null,
            status = null,
            version = null,
            created_at = null,
            updated_at = null,
            transfer_number = transfer,
            greeting = form.greeting?.trim()?.takeIf { it.isNotEmpty() },
            first_line = form.first_line?.trim()?.takeIf { it.isNotEmpty() },
            facts = form.facts.orEmpty()
                .map { AgentFactDto(it.label.trim(), it.value.trim()) }
                .filter { it.label.isNotEmpty() && it.value.isNotEmpty() },
        )
        saving = true
        try {
            val existing = savedId
            val saved = if (preview) {
                if (existing == null) AgentPreview.create(body) else AgentPreview.update(existing, body)
            } else if (existing == null) {
                try {
                    ApiClient.productApi.createAgent(body)
                } catch (e: Exception) {
                    if (!e.isNotDeployedYet()) throw e
                    preview = true
                    AgentPreview.create(body)
                }
            } else {
                ApiClient.productApi.updateAgent(existing, body)
            }
            form = saved.normalized()
            transferText = displayPhone(form.transfer_number)
            dirty = false
            val id = saved.id ?: existing
            savedId = id
            info = str(R.string.agents_saved)
            if (existing == null && id != null) {
                AgentBuilderHints.openTestStepFor = id
                onSaved(id)
            }
            return id
        } catch (e: Exception) {
            message = friendlyError(e, str(R.string.agents_save_action))
            return null
        } finally {
            saving = false
        }
    }

    suspend fun writeDraft() {
        drafting = true
        message = null
        val request = AgentDraftRequest(
            description = description.trim(),
            language = form.language,
            direction = form.direction,
            template = form.template,
            business_name = businessName,
        )
        val written: AgentDto = try {
            if (preview) AgentPreview.draftFrom(request) else ApiClient.productApi.draftAgent(request)
        } catch (e: Exception) {
            if (e.isNotDeployedYet()) {
                // A new agent then lives in the sample state; an existing one keeps saving to the server.
                if (savedId == null) preview = true
                AgentPreview.draftFrom(request)
            } else {
                message = friendlyError(e, str(R.string.agents_draft_action))
                drafting = false
                return
            }
        }
        val draft = written.normalized()
        form = form.copy(
            name = form.name.ifBlank { draft.name },
            instructions = draft.instructions.ifBlank { form.instructions },
            greeting = draft.greeting ?: form.greeting,
            first_line = draft.first_line ?: form.first_line,
            facts = if (draft.facts.orEmpty().isNotEmpty()) draft.facts else form.facts,
            knowledge = draft.knowledge?.takeIf { it.isNotBlank() } ?: form.knowledge,
            connectors = if (form.connectors.orEmpty().isEmpty()) draft.connectors else form.connectors,
            voice_id = form.voice_id ?: draft.voice_id,
            handover_rules = form.handover_rules ?: draft.handover_rules,
            record_calls = form.record_calls ?: draft.record_calls,
            extra_languages = if (form.extra_languages.orEmpty().isEmpty()) draft.extra_languages else form.extra_languages,
        )
        if (transferText.isBlank()) transferText = displayPhone(draft.transfer_number)
        dirty = true
        drafting = false
        step = STEP_REVIEW
    }

    suspend fun publish() {
        val id = savedId ?: return
        publishing = true
        message = null
        info = null
        try {
            val live = if (preview) AgentPreview.publish(id) ?: form.copy(status = "live") else ApiClient.productApi.publishAgent(id)
            form = live.normalized()
            dirty = false
            info = str(R.string.agents_live_now)
        } catch (e: Exception) {
            message = friendlyError(e, str(R.string.agents_publish_action))
        }
        publishing = false
    }

    fun callMeFailed(e: Exception) {
        if (e is HttpException && (e.code() == 503 || e.isNotDeployedYet())) {
            info = str(R.string.agents_call_engine_not_ready)
        } else {
            message = (e as? HttpException)?.takeIf { it.code() == 403 }?.serverDetail()
                ?: friendlyError(e, str(R.string.agents_call_me_action))
        }
    }

    suspend fun callMe(phone: String) {
        val id = savedId ?: return
        message = null
        info = null
        val e164 = PhoneNumbers.toE164(phone)
        if (e164 == null) {
            message = str(R.string.agents_transfer_invalid)
            return
        }
        if (preview) {
            info = str(R.string.agents_calling_you)
            return
        }
        try {
            ApiClient.productApi.callMe(id, CallMeRequest(e164))
            info = str(R.string.agents_calling_you)
        } catch (e: Exception) {
            if (e is HttpException && e.code() == 403) {
                // A new number has to be proved first. A plan refusal is also a 403,
                // and asking for the code shows the server's reason for it.
                try {
                    ApiClient.productApi.callMeCode(id, CallMeRequest(e164))
                    codePhone = e164
                } catch (inner: Exception) {
                    callMeFailed(inner)
                }
            } else {
                callMeFailed(e)
            }
        }
    }

    suspend fun verifyAndCall(phone: String, code: String) {
        val id = savedId ?: return
        message = null
        try {
            ApiClient.productApi.callMeVerify(id, VerifyPhoneRequest(phone, code))
        } catch (e: Exception) {
            callMeFailed(e)
            return
        }
        callMe(phone)
    }

    suspend fun delete() {
        val id = savedId ?: return
        message = null
        try {
            if (preview) {
                AgentPreview.delete(id)
            } else {
                val response = ApiClient.productApi.deleteAgent(id)
                if (!response.isSuccessful && response.code() != 404) throw HttpException(response)
            }
            onBack()
        } catch (e: Exception) {
            message = friendlyError(e, str(R.string.agents_delete_action))
        }
    }

    Scaffold(
        topBar = {
            TopAppBar(
                title = { FitText(if (savedId == null) str(R.string.agents_new_title) else form.name.ifBlank { str(R.string.agents_edit_title) }) },
                navigationIcon = { BackButton(onBack) },
                actions = {
                    if (savedId != null) {
                        Box {
                            IconButton(onClick = { showMenu = true }) {
                                Icon(Icons.Default.MoreVert, contentDescription = str(R.string.agents_more))
                            }
                            DropdownMenu(expanded = showMenu, onDismissRequest = { showMenu = false }) {
                                DropdownMenuItem(
                                    text = { Text(str(R.string.agents_delete)) },
                                    leadingIcon = { Icon(Icons.Default.Delete, contentDescription = null) },
                                    onClick = {
                                        showMenu = false
                                        showDelete = true
                                    },
                                )
                            }
                        }
                    }
                },
            )
        },
    ) { padding ->
        Column(modifier = Modifier.fillMaxSize().padding(padding)) {
            TabRow(selectedTabIndex = step) {
                listOf(R.string.agents_step_describe, R.string.agents_step_review, R.string.agents_step_test).forEachIndexed { i, label ->
                    Tab(
                        selected = step == i,
                        onClick = { step = i; message = null },
                        text = { FitText(str(label)) },
                    )
                }
            }
            if (loading) {
                LinearProgressIndicator(modifier = Modifier.fillMaxWidth())
                return@Column
            }
            loadError?.let { err ->
                ErrorState(message = err, onRetry = { scope.launch { load() } }, modifier = Modifier.padding(16.dp))
                return@Column
            }

            LazyColumn(
                modifier = Modifier.fillMaxSize(),
                contentPadding = PaddingValues(16.dp),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                if (preview) item { AgentPreviewBanner() }
                when (step) {
                    STEP_DESCRIBE -> describeStep(
                        description = description,
                        onDescription = { description = it },
                        form = form,
                        templates = templates,
                        existing = savedId != null,
                        drafting = drafting,
                        onTemplate = { t ->
                            edit {
                                it.copy(
                                    template = t.id,
                                    direction = if (savedId == null) t.direction ?: it.direction else it.direction,
                                )
                            }
                        },
                        onDirection = { d -> edit { it.copy(direction = d) } },
                        onLanguage = { code -> edit { it.copy(language = code) } },
                        onWrite = { scope.launch { writeDraft() } },
                        onWriteMyself = {
                            if (form.instructions.isBlank()) {
                                val t = templates.firstOrNull { it.id == form.template }
                                edit {
                                    it.copy(
                                        instructions = t?.instructions.orEmpty(),
                                        name = it.name.ifBlank { t?.title.orEmpty() },
                                    )
                                }
                            }
                            step = STEP_REVIEW
                        },
                    )
                    STEP_REVIEW -> reviewStep(
                        form = form,
                        transferText = transferText,
                        onTransfer = { transferText = it; dirty = true },
                        voiceName = voiceName,
                        connectors = connectors,
                        saving = saving,
                        onEdit = { change -> edit(change) },
                        onChooseVoice = { showVoicePicker = true },
                        onSave = { scope.launch { if (save() != null) step = STEP_TEST } },
                    )
                    else -> testStep(
                        form = form,
                        saved = savedId != null,
                        dirty = dirty,
                        saving = saving,
                        publishing = publishing,
                        chat = chat,
                        onSendChat = { text, done -> scope.launch { done(chat?.send(text) == true) } },
                        onSave = { scope.launch { save() } },
                        onTest = { savedId?.let(onTest) },
                        onCallMe = { showCallMe = true },
                        onPublish = { scope.launch { publish() } },
                    )
                }
                message?.let { msg ->
                    item { Text(msg, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodyMedium) }
                }
                info?.let { msg ->
                    item { Text(msg, color = MaterialTheme.colorScheme.onSurface, style = MaterialTheme.typography.bodyMedium) }
                }
                item { Spacer(Modifier.height(24.dp)) }
            }
        }
    }

    if (showVoicePicker) {
        VoicePickerDialog(
            language = form.language,
            selectedVoiceId = form.voice_id,
            onPick = { id, name ->
                edit { it.copy(voice_id = id) }
                voiceName = name
                showVoicePicker = false
            },
            onDismiss = { showVoicePicker = false },
        )
    }

    if (showDelete) {
        AlertDialog(
            onDismissRequest = { showDelete = false },
            title = { Text(str(R.string.agents_delete_title)) },
            text = { Text(str(R.string.agents_delete_body)) },
            confirmButton = {
                TertiaryButton(
                    onClick = {
                        showDelete = false
                        scope.launch { delete() }
                    },
                    colors = ButtonDefaults.textButtonColors(contentColor = MaterialTheme.colorScheme.error),
                ) { Text(str(R.string.agents_delete_confirm)) }
            },
            dismissButton = {
                TertiaryButton(onClick = { showDelete = false }) { Text(str(R.string.cancel)) }
            },
        )
    }

    if (showCallMe) {
        AgentCallMeDialog(
            initialPhone = ownerPhone,
            onDismiss = { showCallMe = false },
            onCall = { phone ->
                showCallMe = false
                ownerPhone = phone
                scope.launch { callMe(phone) }
            },
        )
    }

    codePhone?.let { phone ->
        AgentCallCodeDialog(
            onDismiss = { codePhone = null },
            onConfirm = { code ->
                codePhone = null
                scope.launch { verifyAndCall(phone, code) }
            },
        )
    }
}

// ---- Step 1: describe ------------------------------------------------------------------

private fun LazyListScope.describeStep(
    description: String,
    onDescription: (String) -> Unit,
    form: AgentDto,
    templates: List<AgentTemplateDto>,
    existing: Boolean,
    drafting: Boolean,
    onTemplate: (AgentTemplateDto) -> Unit,
    onDirection: (String) -> Unit,
    onLanguage: (String) -> Unit,
    onWrite: () -> Unit,
    onWriteMyself: () -> Unit,
) {
    item {
        // The question is long, so it sits above the box instead of as a label that would be cut off.
        Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
            AgentSectionTitle(str(R.string.agents_describe_label))
            OutlinedTextField(
                value = description,
                onValueChange = onDescription,
                placeholder = { Text(str(R.string.agents_describe_hint)) },
                minLines = 4,
                modifier = Modifier.fillMaxWidth(),
            )
        }
    }
    item { AgentSectionTitle(str(R.string.agents_job)) }
    templates.forEach { t ->
        item(key = "tpl-${t.id}") {
            AgentChoiceRow(
                title = t.title,
                subtitle = t.description,
                selected = (form.template ?: "custom") == t.id,
                onClick = { onTemplate(t) },
            )
        }
    }
    item { AgentSectionTitle(str(R.string.agents_direction)) }
    AGENT_DIRECTIONS.forEach { d ->
        item(key = "dir-$d") {
            AgentChoiceRow(
                title = agentDirectionLabel(d),
                subtitle = agentDirectionSub(d),
                selected = form.direction == d,
                onClick = { onDirection(d) },
            )
        }
    }
    item { AgentLanguagePicker(code = form.language, onPick = onLanguage) }
    if (existing) {
        item {
            Text(
                str(R.string.agents_rewrite_note),
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
    item {
        val longEnough = description.trim().length >= 15
        Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
            PrimaryButton(onClick = onWrite, enabled = longEnough && !drafting, modifier = Modifier.fillMaxWidth()) {
                if (drafting) {
                    CircularProgressIndicator(modifier = Modifier.size(18.dp), strokeWidth = 2.dp)
                    Spacer(Modifier.width(8.dp))
                    Text(str(R.string.agents_writing))
                } else {
                    Text(str(R.string.agents_write_my_agent))
                }
            }
            if (description.isNotBlank() && !longEnough) {
                Text(
                    str(R.string.agents_describe_too_short),
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            TertiaryButton(onClick = onWriteMyself, modifier = Modifier.fillMaxWidth()) {
                Text(str(R.string.agents_write_myself))
            }
        }
    }
}

// ---- Step 2: review and edit -----------------------------------------------------------

private fun LazyListScope.reviewStep(
    form: AgentDto,
    transferText: String,
    onTransfer: (String) -> Unit,
    voiceName: String?,
    connectors: List<ConnectorDto>?,
    saving: Boolean,
    onEdit: ((AgentDto) -> AgentDto) -> Unit,
    onChooseVoice: () -> Unit,
    onSave: () -> Unit,
) {
    item {
        OutlinedTextField(
            value = form.name,
            onValueChange = { v -> onEdit { it.copy(name = v) } },
            label = { Text(str(R.string.agents_name)) },
            singleLine = true,
            modifier = Modifier.fillMaxWidth(),
        )
    }
    item {
        OutlinedTextField(
            value = form.instructions,
            onValueChange = { v -> onEdit { it.copy(instructions = v) } },
            label = { Text(str(R.string.agents_instructions)) },
            supportingText = { Text(str(R.string.agents_instructions_help)) },
            minLines = 5,
            modifier = Modifier.fillMaxWidth(),
        )
    }
    if (form.direction != "outbound") {
        item {
            AgentOpeningField(
                label = str(R.string.agents_greeting),
                value = form.greeting.orEmpty(),
                onChange = { v -> onEdit { it.copy(greeting = v) } },
            )
        }
    }
    if (form.direction != "inbound") {
        item {
            AgentOpeningField(
                label = str(R.string.agents_first_line),
                value = form.first_line.orEmpty(),
                onChange = { v -> onEdit { it.copy(first_line = v) } },
            )
        }
    }

    // Facts
    item {
        Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
            AgentSectionTitle(str(R.string.agents_facts))
            AgentHelpText(str(R.string.agents_facts_help))
        }
    }
    val facts = form.facts.orEmpty()
    facts.forEachIndexed { index, fact ->
        item(key = "fact-$index") {
            OutlinedCard(modifier = Modifier.fillMaxWidth()) {
                Row(modifier = Modifier.padding(start = 12.dp, top = 8.dp, bottom = 12.dp), verticalAlignment = Alignment.Top) {
                    Column(modifier = Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        OutlinedTextField(
                            value = fact.label,
                            onValueChange = { v ->
                                onEdit { a -> a.copy(facts = a.facts.orEmpty().agentReplaceAt(index) { it.copy(label = v) }) }
                            },
                            label = { Text(str(R.string.agents_fact_label)) },
                            singleLine = true,
                            modifier = Modifier.fillMaxWidth(),
                        )
                        OutlinedTextField(
                            value = fact.value,
                            onValueChange = { v ->
                                onEdit { a -> a.copy(facts = a.facts.orEmpty().agentReplaceAt(index) { it.copy(value = v) }) }
                            },
                            label = { Text(str(R.string.agents_fact_value)) },
                            modifier = Modifier.fillMaxWidth(),
                        )
                    }
                    IconButton(onClick = {
                        onEdit { a -> a.copy(facts = a.facts.orEmpty().filterIndexed { i, _ -> i != index }) }
                    }) {
                        Icon(Icons.Default.Close, contentDescription = str(R.string.agents_fact_remove))
                    }
                }
            }
        }
    }
    item {
        TertiaryButton(onClick = { onEdit { it.copy(facts = it.facts.orEmpty() + AgentFactDto("", "")) } }) {
            Icon(Icons.Default.Add, contentDescription = null)
            Spacer(Modifier.width(8.dp))
            Text(str(R.string.agents_fact_add))
        }
    }

    item {
        OutlinedTextField(
            value = form.knowledge.orEmpty(),
            onValueChange = { v -> onEdit { it.copy(knowledge = v) } },
            label = { Text(str(R.string.agents_knowledge)) },
            supportingText = { Text(str(R.string.agents_knowledge_help)) },
            minLines = 3,
            modifier = Modifier.fillMaxWidth(),
        )
    }
    item {
        val digits = transferText.count { it.isDigit() }
        val invalid = digits >= 10 && PhoneNumbers.toE164(transferText) == null
        OutlinedTextField(
            value = transferText,
            onValueChange = onTransfer,
            label = { Text(str(R.string.agents_transfer)) },
            placeholder = { Text("+91 98765 43210") },
            supportingText = {
                Text(if (invalid) str(R.string.agents_transfer_invalid) else str(R.string.agents_transfer_help))
            },
            isError = invalid,
            singleLine = true,
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Phone),
            modifier = Modifier.fillMaxWidth(),
        )
    }
    item {
        OutlinedTextField(
            value = form.handover_rules.orEmpty(),
            onValueChange = { v -> onEdit { it.copy(handover_rules = v) } },
            label = { Text(str(R.string.agents_handover)) },
            placeholder = { Text(str(R.string.agents_handover_hint)) },
            minLines = 2,
            modifier = Modifier.fillMaxWidth(),
        )
    }
    item {
        Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.fillMaxWidth()) {
            Column(modifier = Modifier.weight(1f)) {
                Text(str(R.string.agents_record), style = MaterialTheme.typography.bodyLarge)
                AgentHelpText(str(R.string.agents_record_help))
            }
            Spacer(Modifier.width(8.dp))
            Switch(checked = form.record_calls == true, onCheckedChange = { v -> onEdit { it.copy(record_calls = v) } })
        }
    }

    // Voice
    item {
        OutlinedCard(modifier = Modifier.fillMaxWidth()) {
            Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Icon(Icons.Default.RecordVoiceOver, contentDescription = null)
                    Spacer(Modifier.width(8.dp))
                    Column(modifier = Modifier.weight(1f)) {
                        Text(str(R.string.agents_voice), style = MaterialTheme.typography.titleSmall)
                        Text(
                            voiceName ?: form.voice_id?.let(::humanize) ?: str(R.string.agents_voice_default),
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
                SecondaryButton(onClick = onChooseVoice) { Text(str(R.string.agents_voice_choose)) }
            }
        }
    }

    // Connectors
    item {
        Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
            AgentSectionTitle(str(R.string.agents_connectors))
            AgentHelpText(str(R.string.agents_connectors_help))
        }
    }
    when {
        connectors == null -> item { LinearProgressIndicator(modifier = Modifier.fillMaxWidth()) }
        connectors.isEmpty() -> item { AgentHelpText(str(R.string.agents_connectors_none)) }
        else -> connectors.forEach { c ->
            item(key = "conn-${c.slug}") {
                val enabled = c.slug in form.connectors.orEmpty()
                val usable = c.connected || c.status == "active"
                Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.fillMaxWidth()) {
                    Checkbox(
                        checked = enabled && usable,
                        enabled = usable,
                        onCheckedChange = { on ->
                            onEdit { a ->
                                val now = a.connectors.orEmpty()
                                a.copy(connectors = if (on) (now + c.slug).distinct() else now - c.slug)
                            }
                        },
                    )
                    Column(modifier = Modifier.weight(1f)) {
                        Text(c.name, style = MaterialTheme.typography.bodyLarge)
                        if (!usable) AgentHelpText(str(R.string.agents_connect_in_connectors))
                        else c.connected_account?.let { AgentHelpText(it) }
                    }
                }
            }
        }
    }

    item {
        PrimaryButton(onClick = onSave, enabled = !saving, modifier = Modifier.fillMaxWidth()) {
            Text(if (saving) str(R.string.agents_saving) else str(R.string.agents_save_continue))
        }
    }
}

// ---- Step 3: test and go live ------------------------------------------------------------

private fun LazyListScope.testStep(
    form: AgentDto,
    saved: Boolean,
    dirty: Boolean,
    saving: Boolean,
    publishing: Boolean,
    chat: AgentChatController?,
    onSendChat: (String, (Boolean) -> Unit) -> Unit,
    onSave: () -> Unit,
    onTest: () -> Unit,
    onCallMe: () -> Unit,
    onPublish: () -> Unit,
) {
    if (!saved || dirty) {
        item {
            OutlinedCard(modifier = Modifier.fillMaxWidth()) {
                Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(str(R.string.agents_unsaved), style = MaterialTheme.typography.bodyMedium)
                    PrimaryButton(onClick = onSave, enabled = !saving, modifier = Modifier.fillMaxWidth()) {
                        Text(if (saving) str(R.string.agents_saving) else str(R.string.agents_save))
                    }
                }
            }
        }
    }
    item {
        ElevatedCard(modifier = Modifier.fillMaxWidth()) {
            Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(str(R.string.agents_test_heading), style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
                SecondaryButton(onClick = onTest, enabled = saved, modifier = Modifier.fillMaxWidth()) {
                    Icon(Icons.Default.Mic, contentDescription = null)
                    Spacer(Modifier.width(8.dp))
                    Text(str(R.string.agents_test_in_app))
                }
                AgentHelpText(str(R.string.agents_test_in_app_sub))
                SecondaryButton(onClick = onCallMe, enabled = saved, modifier = Modifier.fillMaxWidth()) {
                    Icon(Icons.Default.Phone, contentDescription = null)
                    Spacer(Modifier.width(8.dp))
                    Text(str(R.string.agents_call_me))
                }
                AgentHelpText(str(R.string.agents_call_me_sub))
            }
        }
    }
    if (chat != null) {
        item(key = "chat") { InlineChatTest(chat = chat, onSend = onSendChat) }
    }
    item {
        ElevatedCard(modifier = Modifier.fillMaxWidth()) {
            Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(
                        str(R.string.agents_go_live),
                        style = MaterialTheme.typography.titleMedium,
                        fontWeight = FontWeight.SemiBold,
                        modifier = Modifier.weight(1f),
                    )
                    AgentStatusLabel(form.status)
                }
                if (form.status == "live") {
                    AgentHelpText(str(R.string.agents_live_now))
                } else {
                    AgentHelpText(str(R.string.agents_go_live_help))
                    PrimaryButton(onClick = onPublish, enabled = saved && !dirty && !publishing, modifier = Modifier.fillMaxWidth()) {
                        Text(if (publishing) str(R.string.agents_going_live) else str(R.string.agents_go_live))
                    }
                }
            }
        }
    }
}

@Composable
private fun InlineChatTest(chat: AgentChatController, onSend: (String, (Boolean) -> Unit) -> Unit) {
    OutlinedCard(modifier = Modifier.fillMaxWidth()) {
        Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Text(str(R.string.agents_chat_heading), style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
            AgentHelpText(str(R.string.agents_chat_help))
            chat.lines.forEach { AgentChatBubble(it) }
            chat.error?.let { Text(it, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodyMedium) }
            AgentChatInput(busy = chat.busy, onSend = onSend)
            if (chat.lines.isNotEmpty()) {
                TertiaryButton(onClick = { chat.reset() }) { Text(str(R.string.agents_chat_restart)) }
            }
        }
    }
}

// ---- Small pieces ----------------------------------------------------------------------

@Composable
private fun AgentSectionTitle(text: String) {
    Text(text, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
}

@Composable
private fun AgentHelpText(text: String) {
    Text(text, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
}

@Composable
private fun AgentChoiceRow(title: String, subtitle: String?, selected: Boolean, onClick: () -> Unit) {
    OutlinedCard(modifier = Modifier.fillMaxWidth()) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .selectable(selected = selected, onClick = onClick, role = Role.RadioButton)
                .padding(horizontal = 8.dp, vertical = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            RadioButton(selected = selected, onClick = null)
            Spacer(Modifier.width(8.dp))
            Column(modifier = Modifier.weight(1f)) {
                Text(title, style = MaterialTheme.typography.bodyLarge, fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Normal)
                if (!subtitle.isNullOrBlank()) AgentHelpText(subtitle)
            }
        }
    }
}

@Composable
private fun AgentOpeningField(label: String, value: String, onChange: (String) -> Unit) {
    val notAi = value.isNotBlank() && !firstLineSaysAi(value)
    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
        OutlinedTextField(
            value = value,
            onValueChange = onChange,
            label = { Text(label) },
            supportingText = { Text(str(R.string.agents_opening_help)) },
            minLines = 2,
            modifier = Modifier.fillMaxWidth(),
        )
        if (notAi) {
            Row(verticalAlignment = Alignment.Top) {
                Icon(Icons.Default.Warning, contentDescription = null, tint = MaterialTheme.colorScheme.error, modifier = Modifier.size(18.dp))
                Spacer(Modifier.width(6.dp))
                Text(
                    str(R.string.agents_opening_not_ai),
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.error,
                )
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun AgentLanguagePicker(code: String, onPick: (String) -> Unit) {
    var open by remember { mutableStateOf(false) }
    ExposedDropdownMenuBox(expanded = open, onExpandedChange = { open = it }) {
        OutlinedTextField(
            value = agentCodeLabel(code),
            onValueChange = {},
            readOnly = true,
            label = { Text(str(R.string.agents_language)) },
            trailingIcon = { ExposedDropdownMenuDefaults.TrailingIcon(expanded = open) },
            modifier = Modifier.menuAnchor(MenuAnchorType.PrimaryNotEditable).fillMaxWidth(),
        )
        ExposedDropdownMenu(expanded = open, onDismissRequest = { open = false }) {
            AGENT_LANGUAGE_CODES.forEach { c ->
                DropdownMenuItem(text = { Text(agentCodeLabel(c)) }, onClick = { onPick(c); open = false })
            }
        }
    }
}

@Composable
private fun AgentCallMeDialog(initialPhone: String, onDismiss: () -> Unit, onCall: (String) -> Unit) {
    var phone by remember { mutableStateOf(initialPhone.ifBlank { "+91 " }) }
    val valid = PhoneNumbers.toE164(phone) != null
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(str(R.string.agents_call_me_title)) },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(str(R.string.agents_call_me_body))
                OutlinedTextField(
                    value = phone,
                    onValueChange = { phone = it },
                    label = { Text(str(R.string.agents_phone)) },
                    singleLine = true,
                    isError = phone.count { it.isDigit() } >= 12 && !valid,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Phone),
                    modifier = Modifier.fillMaxWidth(),
                )
            }
        },
        confirmButton = {
            TertiaryButton(onClick = { onCall(phone) }, enabled = valid) { Text(str(R.string.agents_call_now)) }
        },
        dismissButton = {
            TertiaryButton(onClick = onDismiss) { Text(str(R.string.cancel)) }
        },
    )
}

@Composable
private fun AgentCallCodeDialog(onDismiss: () -> Unit, onConfirm: (String) -> Unit) {
    var code by remember { mutableStateOf("") }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(str(R.string.agents_code_title)) },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(str(R.string.agents_code_body))
                OutlinedTextField(
                    value = code,
                    onValueChange = { new -> code = new.filter { it.isDigit() }.take(6) },
                    label = { Text(str(R.string.agents_code_label)) },
                    singleLine = true,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                    modifier = Modifier.fillMaxWidth(),
                )
            }
        },
        confirmButton = {
            TertiaryButton(onClick = { onConfirm(code) }, enabled = code.length == 6) { Text(str(R.string.agents_code_confirm)) }
        },
        dismissButton = {
            TertiaryButton(onClick = onDismiss) { Text(str(R.string.cancel)) }
        },
    )
}

private inline fun <T> List<T>.agentReplaceAt(index: Int, change: (T) -> T): List<T> =
    mapIndexed { i, item -> if (i == index) change(item) else item }
