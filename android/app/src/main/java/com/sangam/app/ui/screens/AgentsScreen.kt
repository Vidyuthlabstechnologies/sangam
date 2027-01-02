package com.sangam.app.ui.screens

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.SupportAgent
import androidx.compose.material3.ElevatedCard
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedCard
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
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
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import com.sangam.app.R
import com.sangam.app.network.AgentChatReplyDto
import com.sangam.app.network.AgentChatTurnDto
import com.sangam.app.network.AgentDraftRequest
import com.sangam.app.network.AgentDto
import com.sangam.app.network.AgentFactDto
import com.sangam.app.network.AgentTemplateDto
import com.sangam.app.network.AgentToolCallDto
import com.sangam.app.network.ApiClient
import com.sangam.app.network.ConnectorDto
import com.sangam.app.network.isNotDeployedYet
import com.sangam.app.ui.components.BackButton
import com.sangam.app.ui.components.ErrorState
import com.sangam.app.ui.components.FitText
import com.sangam.app.ui.components.PrimaryButton
import com.sangam.app.ui.components.StatusLabel
import com.sangam.app.ui.components.agentLanguageForCode
import com.sangam.app.ui.components.agentLanguageLabel
import com.sangam.app.ui.components.friendlyError
import com.sangam.app.ui.components.humanize
import com.sangam.app.ui.components.str
import kotlinx.coroutines.launch

/** The agent's business, by its own list of builder agents. */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun AgentsScreen(onBack: () -> Unit, onOpenAgent: (String) -> Unit, onCreateAgent: () -> Unit) {
    val scope = rememberCoroutineScope()
    var agents by remember { mutableStateOf<List<AgentDto>>(emptyList()) }
    var templates by remember { mutableStateOf<List<AgentTemplateDto>>(emptyList()) }
    var loading by remember { mutableStateOf(true) }
    var error by remember { mutableStateOf<String?>(null) }
    var preview by remember { mutableStateOf(false) }

    suspend fun refresh() {
        loading = true
        error = null
        try {
            agents = ApiClient.productApi.agents().orEmpty().filter { it.status != "archived" && it.id != null }
            preview = false
            templates = runCatching { ApiClient.productApi.agentTemplates().orEmpty() }.getOrDefault(emptyList())
        } catch (e: Exception) {
            if (e.isNotDeployedYet()) {
                preview = true
                agents = AgentPreview.agents.toList()
            } else {
                error = friendlyError(e, str(R.string.agents_load_action))
            }
        }
        loading = false
    }

    LaunchedEffect(Unit) { refresh() }

    Scaffold(
        topBar = {
            TopAppBar(
                title = { FitText(str(R.string.agents_title)) },
                navigationIcon = { BackButton(onBack) },
                actions = {
                    IconButton(onClick = { scope.launch { refresh() } }) {
                        Icon(Icons.Default.Refresh, contentDescription = str(R.string.refresh))
                    }
                },
            )
        },
    ) { padding ->
        LazyColumn(
            modifier = Modifier.fillMaxSize().padding(padding),
            contentPadding = PaddingValues(16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            if (preview) item { AgentPreviewBanner() }
            item {
                PrimaryButton(onClick = onCreateAgent, modifier = Modifier.fillMaxWidth()) {
                    Icon(Icons.Default.Add, contentDescription = null)
                    Spacer(Modifier.width(8.dp))
                    Text(str(R.string.agents_create))
                }
            }
            if (loading && agents.isEmpty()) {
                item { LinearProgressIndicator(modifier = Modifier.fillMaxWidth()) }
            }
            error?.let { msg ->
                item { ErrorState(message = msg, onRetry = { scope.launch { refresh() } }) }
            }
            if (!loading && error == null && agents.isEmpty()) {
                item { AgentsEmptyState() }
            }
            items(agents, key = { it.id ?: it.name }) { agent ->
                AgentRow(agent = agent, templates = templates, onClick = { agent.id?.let(onOpenAgent) })
            }
        }
    }
}

@Composable
private fun AgentsEmptyState() {
    OutlinedCard(modifier = Modifier.fillMaxWidth()) {
        Column(
            modifier = Modifier.fillMaxWidth().padding(20.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            Icon(Icons.Default.SupportAgent, contentDescription = null, tint = MaterialTheme.colorScheme.onSurfaceVariant)
            Text(str(R.string.agents_empty_title), style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
            Text(
                str(R.string.agents_empty_body),
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}

@Composable
private fun AgentRow(agent: AgentDto, templates: List<AgentTemplateDto>, onClick: () -> Unit) {
    ElevatedCard(onClick = onClick, modifier = Modifier.fillMaxWidth()) {
        Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(
                    agent.name.ifBlank { agentTemplateTitle(agent.template, templates) },
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.SemiBold,
                    modifier = Modifier.weight(1f),
                )
                Spacer(Modifier.width(8.dp))
                AgentStatusLabel(agent.status)
            }
            Text(
                str(R.string.agents_row_meta, agentTemplateTitle(agent.template, templates), agentCodeLabel(agent.language)),
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            Text(
                agentDirectionLabel(agent.direction),
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}

@Composable
internal fun AgentStatusLabel(status: String?) {
    if (status == "live") {
        StatusLabel(
            str(R.string.agents_status_live),
            container = MaterialTheme.colorScheme.primary,
            content = MaterialTheme.colorScheme.onPrimary,
        )
    } else {
        StatusLabel(str(R.string.agents_status_draft))
    }
}

@Composable
internal fun AgentPreviewBanner(modifier: Modifier = Modifier) {
    Surface(
        modifier = modifier.fillMaxWidth(),
        shape = RoundedCornerShape(12.dp),
        color = MaterialTheme.colorScheme.surfaceVariant,
        contentColor = MaterialTheme.colorScheme.onSurfaceVariant,
    ) {
        Text(
            str(R.string.preview_data_banner),
            style = MaterialTheme.typography.bodyMedium,
            modifier = Modifier.padding(12.dp),
        )
    }
}

// ---- Shared helpers for the agent screens ----------------------------------------

/** Language codes the agent API takes, in the order people pick from. */
internal val AGENT_LANGUAGE_CODES = listOf("hi", "en", "te", "ta", "kn", "ml", "mr", "gu", "bn", "pa", "od")

/** "kn" -> "ಕನ್ನಡ (Kannada)". */
internal fun agentCodeLabel(code: String?): String {
    if (code.isNullOrBlank()) return ""
    return agentLanguageForCode(code)?.let(::agentLanguageLabel) ?: code
}

/** "kn-IN" or "kn" -> "kn" if the agent API speaks it. */
internal fun agentCodeFromBusiness(raw: String?): String? =
    raw?.substringBefore('-')?.lowercase()?.let { if (it == "or") "od" else it }?.takeIf { it in AGENT_LANGUAGE_CODES }

internal val AGENT_DIRECTIONS = listOf("inbound", "outbound", "both")

internal fun agentDirectionLabel(direction: String?): String = when (direction) {
    "outbound" -> str(R.string.agents_dir_outbound)
    "both" -> str(R.string.agents_dir_both)
    else -> str(R.string.agents_dir_inbound)
}

internal fun agentDirectionSub(direction: String?): String = when (direction) {
    "outbound" -> str(R.string.agents_dir_outbound_sub)
    "both" -> str(R.string.agents_dir_both_sub)
    else -> str(R.string.agents_dir_inbound_sub)
}

/** Used when GET /agents/templates is not there yet. */
internal fun fallbackAgentTemplates(): List<AgentTemplateDto> = listOf(
    agentTpl("receptionist", R.string.agents_tpl_receptionist, R.string.agents_tpl_receptionist_sub, "inbound", listOf("googlecalendar")),
    agentTpl("lead_qualifier", R.string.agents_tpl_lead_qualifier, R.string.agents_tpl_lead_qualifier_sub, "outbound", listOf("googlesheets")),
    agentTpl("appointment", R.string.agents_tpl_appointment, R.string.agents_tpl_appointment_sub, "both", listOf("googlecalendar")),
    agentTpl("collections", R.string.agents_tpl_collections, R.string.agents_tpl_collections_sub, "outbound", emptyList()),
    agentTpl("survey", R.string.agents_tpl_survey, R.string.agents_tpl_survey_sub, "outbound", listOf("googlesheets")),
    agentTpl("order_status", R.string.agents_tpl_order_status, R.string.agents_tpl_order_status_sub, "inbound", emptyList()),
    agentTpl("custom", R.string.agents_tpl_custom, R.string.agents_tpl_custom_sub, "inbound", emptyList()),
)

private fun agentTpl(id: String, title: Int, sub: Int, direction: String, connectors: List<String>) = AgentTemplateDto(
    id = id,
    title = str(title),
    description = str(sub),
    direction = direction,
    instructions = null,
    outcome_fields = emptyList(),
    suggested_connectors = connectors,
)

internal fun agentTemplateTitle(id: String?, templates: List<AgentTemplateDto>): String {
    val key = id ?: "custom"
    templates.firstOrNull { it.id == key }?.let { return it.title }
    fallbackAgentTemplates().firstOrNull { it.id == key }?.let { return it.title }
    return humanize(key)
}

/** A list from Gson may hold nulls in fields Kotlin thinks cannot be null. */
@Suppress("USELESS_ELVIS", "SENSELESS_COMPARISON")
internal fun AgentDto.normalized(): AgentDto = copy(
    name = name ?: "",
    language = language ?: "hi",
    direction = direction ?: "inbound",
    instructions = instructions ?: "",
    facts = facts.orEmpty().filter { it != null && it.label != null && it.value != null },
    connectors = connectors.orEmpty(),
    extra_languages = extra_languages.orEmpty(),
)

// ---- Preview data (routes not deployed yet) ------------------------------------------

/**
 * Sample agents and replies so the builder can be shown before the agent routes are
 * deployed. Writes change this in-memory state only; nothing leaves the phone.
 */
internal object AgentPreview {
    val agents: MutableList<AgentDto> = mutableListOf(
        AgentDto(
            id = "preview-clinic",
            name = "Clinic front desk",
            language = "hi",
            direction = "inbound",
            template = "receptionist",
            instructions = "Answer calls for Sharma Dental Clinic, Indiranagar. Tell callers our timings and fees, " +
                "book visits in the calendar, and take a message for the doctor if needed. Be warm and brief.",
            greeting = "नमस्ते, शर्मा डेंटल क्लिनिक में आपका स्वागत है। मैं क्लिनिक की AI सहायक हूँ। बताइए, मैं आपकी क्या मदद कर सकती हूँ?",
            facts = listOf(
                AgentFactDto("Consultation fee", "Rs 500"),
                AgentFactDto("Timings", "10 am to 8 pm, Monday to Saturday"),
                AgentFactDto("Address", "12th Main, Indiranagar, Bengaluru"),
            ),
            knowledge = "Teeth cleaning takes 30 minutes. Root canal needs two visits. We accept UPI and cards.",
            connectors = listOf("googlecalendar"),
            transfer_number = "+919845012345",
            handover_rules = "Hand over for tooth pain emergencies and complaints.",
            record_calls = true,
            voice_id = "kavya_hi_conversational",
            status = "live",
            version = 4,
        ),
        AgentDto(
            id = "preview-leads",
            name = "Flat enquiries",
            language = "en",
            direction = "outbound",
            template = "lead_qualifier",
            instructions = "Call people who enquired about 2 and 3 BHK flats at Green Meadows. Find out budget, " +
                "when they want to move, and whether they want a site visit. Add the answers to the leads sheet.",
            first_line = "Hello, this is the AI assistant from Green Meadows Homes. You had asked about our flats. Is this a good time for two minutes?",
            facts = listOf(
                AgentFactDto("2 BHK price", "Rs 68 lakh onwards"),
                AgentFactDto("3 BHK price", "Rs 92 lakh onwards"),
            ),
            knowledge = "Possession in March 2027. Clubhouse, pool and covered parking.",
            connectors = listOf("googlesheets"),
            handover_rules = "Hand over if they want to negotiate the price.",
            record_calls = false,
            status = "draft",
            version = 1,
        ),
    )

    private var counter = 0

    fun find(id: String): AgentDto? = agents.firstOrNull { it.id == id }

    fun create(agent: AgentDto): AgentDto {
        counter += 1
        val saved = agent.copy(id = "preview-new-$counter", status = "draft", version = 1)
        agents.add(saved)
        return saved
    }

    fun update(id: String, agent: AgentDto): AgentDto {
        val old = find(id)
        val saved = agent.copy(id = id, status = old?.status ?: "draft", version = (old?.version ?: 0) + 1)
        val i = agents.indexOfFirst { it.id == id }
        if (i >= 0) agents[i] = saved else agents.add(saved)
        return saved
    }

    fun publish(id: String): AgentDto? {
        val i = agents.indexOfFirst { it.id == id }
        if (i < 0) return null
        agents[i] = agents[i].copy(status = "live")
        return agents[i]
    }

    fun delete(id: String) {
        agents.removeAll { it.id == id }
    }

    fun connectors(): List<ConnectorDto> = listOf(
        ConnectorDto("googlecalendar", "Google Calendar", "Calendar", null, null, true, "clinic@example.com", "active", false, emptyList()),
        ConnectorDto("googlesheets", "Google Sheets", "Sheets", null, null, true, "clinic@example.com", "active", false, emptyList()),
        ConnectorDto("hubspot", "HubSpot", "CRM", null, null, false, null, "not_connected", false, emptyList()),
        ConnectorDto("whatsapp", "WhatsApp", "Messages", null, null, false, null, "not_connected", false, emptyList()),
    )

    /** A plausible draft built from what the owner typed. */
    fun draftFrom(req: AgentDraftRequest): AgentDto {
        val template = req.template ?: "receptionist"
        val hindi = req.language == "hi"
        val business = req.business_name?.takeIf { it.isNotBlank() }
        val job = when (template) {
            "lead_qualifier" -> "Call people who enquired, find out what they need, their budget and when they want to buy, and note who is interested."
            "appointment" -> "Book, move and remind customers about appointments. Offer free slots and confirm the time clearly."
            "collections" -> "Politely remind customers about payments due, note when they promise to pay, and never threaten."
            "survey" -> "Ask a few short questions about their last visit and note the answers. Thank them at the end."
            "order_status" -> "Tell customers where their order is and when it will arrive. Take a message if you cannot find it."
            "custom" -> "Do the job the owner described below."
            else -> "Answer questions about the business, book visits, and take a message when you cannot help."
        }
        val instructions = buildString {
            append(if (business != null) "You answer the phone for $business. " else "You answer the phone for this business. ")
            append(job)
            append("\n\nAbout the business, in the owner's words: ")
            append(req.description.trim())
            append("\n\nKeep each answer short. Only say prices and numbers from the facts. If you are not sure, say you will check and call back.")
        }
        val name = business?.let { "$it ${agentTemplateTitle(template, emptyList()).lowercase()}" }
            ?: agentTemplateTitle(template, emptyList())
        val inbound = req.direction != "outbound"
        val outbound = req.direction != "inbound"
        val who = business ?: if (hindi) "हमारे यहाँ" else "our business"
        return AgentDto(
            name = name,
            language = req.language,
            direction = req.direction,
            template = template,
            instructions = instructions,
            greeting = if (!inbound) null else if (hindi) {
                "नमस्ते, $who में आपका स्वागत है। मैं AI सहायक हूँ। बताइए, मैं आपकी क्या मदद कर सकती हूँ?"
            } else {
                "Hello, thank you for calling $who. I am the AI assistant. How can I help you?"
            },
            first_line = if (!outbound) null else if (hindi) {
                "नमस्ते, मैं $who की ओर से AI सहायक बोल रही हूँ। क्या आपसे दो मिनट बात हो सकती है?"
            } else {
                "Hello, this is the AI assistant calling from $who. Is this a good time for two minutes?"
            },
            facts = factsFrom(req.description),
            knowledge = "",
            connectors = emptyList(),
            record_calls = false,
            status = "draft",
        )
    }

    private fun factsFrom(text: String): List<AgentFactDto> {
        val facts = mutableListOf<AgentFactDto>()
        val price = Regex("""((?:[A-Za-z]+\s){0,3}?)(?:is\s|costs\s|for\s|:\s?)?((?:Rs\.?|₹|INR)\s?[\d,]+(?:\s?(?:lakh|thousand|k))?)""", RegexOption.IGNORE_CASE)
        price.findAll(text).take(4).forEach { m ->
            val label = m.groupValues[1].trim().split(' ')
                .filter { it.lowercase() !in setOf("is", "costs", "for", "the", "a", "our", "and") }
                .joinToString(" ").replaceFirstChar { it.uppercase() }
            val value = m.groupValues[2].trim().replace("₹", "Rs ").replace(Regex("^Rs\\.?\\s?", RegexOption.IGNORE_CASE), "Rs ")
            facts.add(AgentFactDto(label.ifBlank { "Price" }, value))
        }
        val hours = Regex("""\d{1,2}(?::\d{2})?\s?(?:am|pm)\s?(?:to|-|till|until)\s?\d{1,2}(?::\d{2})?\s?(?:am|pm)""", RegexOption.IGNORE_CASE)
        hours.find(text)?.let { facts.add(AgentFactDto("Timings", it.value)) }
        return facts
    }

    /** A scripted reply for the text test, using the agent's own facts and connectors. */
    fun chatReply(agent: AgentDto?, history: List<AgentChatTurnDto>, text: String): AgentChatReplyDto {
        val hindi = agent?.language == "hi"
        val t = text.lowercase()
        val facts = agent?.facts.orEmpty()
        val connectors = agent?.connectors.orEmpty()
        fun reply(en: String, hi: String) = if (hindi) hi else en

        if (listOf("person", "human", "manager", "owner", "insaan", "इंसान", "मालिक").any { t.contains(it) }) {
            val number = agent?.transfer_number
            return AgentChatReplyDto(
                reply = if (number != null) reply("Sure, I am connecting you to our team now.", "ज़रूर, मैं आपको अभी हमारी टीम से जोड़ रही हूँ।")
                else reply("Our team will call you back shortly. Is this number fine?", "हमारी टीम आपको जल्द ही वापस कॉल करेगी। क्या यही नंबर ठीक है?"),
                tool_calls = listOf(AgentToolCallDto("transfer_to_human", mapOf("reason" to "caller asked for a person"), if (number != null) "transferring" else "callback requested")),
                action = if (number != null) "transfer" else null,
                call_id = "preview-call",
            )
        }
        if (listOf("bye", "thank", "dhanyavad", "shukriya", "धन्यवाद", "शुक्रिया").any { t.contains(it) }) {
            return AgentChatReplyDto(
                reply = reply("Thank you for calling. Have a good day.", "कॉल करने के लिए धन्यवाद। आपका दिन शुभ हो।"),
                tool_calls = listOf(
                    AgentToolCallDto("record_outcome", mapOf("outcome" to "answered"), "saved"),
                    AgentToolCallDto("end_call", mapOf("reason" to "caller said goodbye"), "ok"),
                ),
                action = "end",
                call_id = "preview-call",
            )
        }
        if (listOf("book", "appointment", "slot", "visit", "tomorrow", "kal", "कल", "समय").any { t.contains(it) }) {
            val calendar = "googlecalendar" in connectors
            return AgentChatReplyDto(
                reply = reply(
                    "I can book you tomorrow at 11 am or 4 pm. Which one suits you?",
                    "मैं आपके लिए कल सुबह 11 बजे या शाम 4 बजे का समय बुक कर सकती हूँ। कौन सा ठीक रहेगा?",
                ),
                tool_calls = if (calendar) listOf(
                    AgentToolCallDto("googlecalendar_find_free_slots", mapOf("day" to "tomorrow"), "11:00, 16:00"),
                ) else emptyList(),
                action = null,
                call_id = "preview-call",
            )
        }
        if (listOf("fee", "price", "cost", "rate", "charge", "kitna", "कितना", "फीस").any { t.contains(it) }) {
            val fact = facts.firstOrNull { f -> f.value.contains("Rs", ignoreCase = true) } ?: facts.firstOrNull()
            return AgentChatReplyDto(
                reply = if (fact != null) reply("${fact.label} is ${fact.value}.", "${fact.label}: ${fact.value}।")
                else reply("Let me confirm that and call you back.", "मैं यह पक्का करके आपको बताती हूँ।"),
                tool_calls = listOf(AgentToolCallDto("search_knowledge", mapOf("query" to text), fact?.let { "${it.label}: ${it.value}" } ?: "nothing found")),
                action = null,
                call_id = "preview-call",
            )
        }
        val opening = if (history.isEmpty()) {
            (if (agent?.direction == "outbound") agent?.first_line else agent?.greeting)?.takeIf { it.isNotBlank() }
        } else null
        return AgentChatReplyDto(
            reply = opening ?: reply(
                "I can help with timings, prices and bookings. What would you like to know?",
                "मैं समय, फीस और बुकिंग में मदद कर सकती हूँ। आप क्या जानना चाहेंगे?",
            ),
            tool_calls = emptyList(),
            action = null,
            call_id = "preview-call",
        )
    }

    /** The voice test without a server: a short conversation shown line by line. */
    fun scriptedConversation(agent: AgentDto?): List<Pair<String, String>> {
        val hindi = agent?.language == "hi"
        val opening = (if (agent?.direction == "outbound") agent?.first_line else agent?.greeting)?.takeIf { it.isNotBlank() }
        return if (hindi) listOf(
            "agent" to (opening ?: "नमस्ते, मैं AI सहायक हूँ। बताइए, मैं आपकी क्या मदद कर सकती हूँ?"),
            "user" to "डॉक्टर साहब से मिलने की फीस कितनी है?",
            "agent" to (agent?.facts.orEmpty().firstOrNull()?.let { "${it.label}: ${it.value}।" } ?: "मैं यह पक्का करके बताती हूँ।"),
            "user" to "कल शाम का समय मिल सकता है?",
            "agent" to "जी, कल शाम 4 बजे का समय खाली है। क्या मैं बुक कर दूँ?",
            "user" to "हाँ, बुक कर दीजिए। धन्यवाद।",
            "agent" to "आपका समय कल शाम 4 बजे बुक हो गया है। धन्यवाद।",
        ) else listOf(
            "agent" to (opening ?: "Hello, I am the AI assistant. How can I help you?"),
            "user" to "Yes, I wanted to know the price.",
            "agent" to (agent?.facts.orEmpty().firstOrNull()?.let { "${it.label} is ${it.value}." } ?: "Let me confirm that and call you back."),
            "user" to "Can someone show me around this Saturday?",
            "agent" to "Sure. Saturday at 11 am or 3 pm, which suits you?",
            "user" to "11 is fine. Thanks.",
            "agent" to "Done, I have noted Saturday at 11 am. Thank you.",
        )
    }
}
