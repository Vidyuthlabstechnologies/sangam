package com.sangam.app.ui.screens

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
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.CallMade
import androidx.compose.material.icons.automirrored.filled.CallReceived
import androidx.compose.material.icons.filled.GraphicEq
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ElevatedCard
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Tab
import androidx.compose.material3.TabRow
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.sangam.app.R
import com.sangam.app.network.ApiClient
import com.sangam.app.network.CallDetailDto
import com.sangam.app.network.CallDto
import com.sangam.app.network.CallTurnDto
import com.sangam.app.network.isNotDeployedYet
import com.sangam.app.ui.components.BackButton
import com.sangam.app.ui.components.ErrorState
import com.sangam.app.ui.components.FitText
import com.sangam.app.ui.components.SecondaryButton
import com.sangam.app.ui.components.StatusLabel
import com.sangam.app.ui.components.displayPhone
import com.sangam.app.ui.components.friendlyError
import com.sangam.app.ui.components.humanize
import com.sangam.app.ui.components.str
import com.sangam.app.util.ServerTime
import kotlinx.coroutines.launch
import java.time.Instant
import java.time.temporal.ChronoUnit

/**
 * Every call the business's agents answered or made, newest first, with a filter for
 * incoming and outgoing. Pages through the server with next_cursor as the list scrolls.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun CallHistoryScreen(onBack: () -> Unit, onOpenCall: (String) -> Unit) {
    val scope = rememberCoroutineScope()
    var tab by remember { mutableIntStateOf(0) }
    var calls by remember { mutableStateOf<List<CallDto>>(emptyList()) }
    var nextCursor by remember { mutableStateOf<String?>(null) }
    var loading by remember { mutableStateOf(true) }
    var loadingMore by remember { mutableStateOf(false) }
    var moreFailed by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    var preview by remember { mutableStateOf(false) }

    val direction: String? = when (tab) {
        1 -> "inbound"
        2 -> "outbound"
        else -> null
    }

    suspend fun loadFirst() {
        loading = true
        error = null
        moreFailed = false
        try {
            val page = ApiClient.productApi.calls(direction = direction)
            calls = page.items.orEmpty()
            nextCursor = page.next_cursor
            preview = false
        } catch (e: Exception) {
            if (e.isNotDeployedYet()) {
                preview = true
                calls = CallsPreview.calls.filter { direction == null || it.direction == direction }
                nextCursor = null
            } else {
                error = friendlyError(e, str(R.string.calls_action_load_calls))
            }
        }
        loading = false
    }

    suspend fun loadMore() {
        val cursor = nextCursor ?: return
        if (loadingMore || preview) return
        loadingMore = true
        moreFailed = false
        try {
            val page = ApiClient.productApi.calls(direction = direction, cursor = cursor)
            val seen = calls.map { it.id }.toSet()
            calls = calls + page.items.orEmpty().filter { it.id !in seen }
            nextCursor = page.next_cursor
        } catch (_: Exception) {
            moreFailed = true
        }
        loadingMore = false
    }

    LaunchedEffect(tab) { loadFirst() }

    Scaffold(
        topBar = {
            TopAppBar(
                title = { FitText(str(R.string.calls_history_title)) },
                navigationIcon = { BackButton(onBack) },
                actions = {
                    IconButton(onClick = { scope.launch { loadFirst() } }) {
                        Icon(Icons.Default.Refresh, contentDescription = str(R.string.calls_refresh))
                    }
                },
            )
        },
    ) { padding ->
        Column(modifier = Modifier.fillMaxSize().padding(padding)) {
            TabRow(selectedTabIndex = tab) {
                listOf(
                    str(R.string.calls_tab_all),
                    str(R.string.calls_tab_incoming),
                    str(R.string.calls_tab_outgoing),
                ).forEachIndexed { i, label ->
                    Tab(selected = tab == i, onClick = { tab = i }, text = { FitText(label) })
                }
            }
            LazyColumn(
                modifier = Modifier.fillMaxSize(),
                contentPadding = PaddingValues(16.dp),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                if (preview) {
                    item { CallsPreviewBanner() }
                }
                if (loading) {
                    item { LinearProgressIndicator(modifier = Modifier.fillMaxWidth()) }
                }
                val err = error
                if (err != null && !loading) {
                    item { ErrorState(err, onRetry = { scope.launch { loadFirst() } }) }
                } else if (!loading && calls.isEmpty()) {
                    item {
                        Text(
                            str(R.string.calls_empty),
                            style = MaterialTheme.typography.bodyLarge,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                            modifier = Modifier.padding(vertical = 24.dp),
                        )
                    }
                }
                items(calls, key = { it.id }) { c ->
                    HistoryCallRow(c, onClick = { onOpenCall(c.id) })
                }
                if (nextCursor != null && !loading && error == null) {
                    item(key = "more-$nextCursor") {
                        if (moreFailed) {
                            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.Center) {
                                SecondaryButton(onClick = { scope.launch { loadMore() } }) {
                                    Text(str(R.string.calls_load_more))
                                }
                            }
                        } else {
                            // Reaching the end of the list fetches the next page.
                            LaunchedEffect(nextCursor) { loadMore() }
                            Row(Modifier.fillMaxWidth().padding(8.dp), horizontalArrangement = Arrangement.Center) {
                                CircularProgressIndicator(modifier = Modifier.size(24.dp), strokeWidth = 2.dp)
                            }
                        }
                    }
                }
                item { Spacer(Modifier.height(24.dp)) }
            }
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun HistoryCallRow(c: CallDto, onClick: () -> Unit) {
    val inbound = c.direction == "inbound"
    val number = callOtherNumber(c.direction, c.from_number, c.to_number)
    ElevatedCard(onClick = onClick, modifier = Modifier.fillMaxWidth()) {
        Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Icon(
                    if (inbound) Icons.AutoMirrored.Filled.CallReceived else Icons.AutoMirrored.Filled.CallMade,
                    contentDescription = if (inbound) str(R.string.calls_incoming_from) else str(R.string.calls_outgoing_to),
                    tint = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.size(20.dp),
                )
                Spacer(Modifier.size(8.dp))
                Text(
                    number?.let { displayPhone(it) } ?: str(R.string.calls_unknown_number),
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.Bold,
                    modifier = Modifier.weight(1f),
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                if (c.has_recording) {
                    Icon(
                        Icons.Default.GraphicEq,
                        contentDescription = str(R.string.calls_has_recording),
                        tint = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.size(20.dp),
                    )
                }
            }
            FlowRow(
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                CallOutcomeLabel(c.outcome)
                c.result?.takeIf { it.isNotBlank() }?.let { StatusLabel(humanize(it).replaceFirstChar { ch -> ch.uppercase() }) }
                val meta = listOfNotNull(
                    c.agent_name?.takeIf { it.isNotBlank() },
                    ServerTime.label(c.started_at).takeIf { it.isNotBlank() },
                    c.duration_seconds?.let { formatCallDuration(it) },
                ).joinToString("  ·  ")
                if (meta.isNotBlank()) {
                    Text(meta, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
            }
            c.summary?.takeIf { it.isNotBlank() }?.let {
                Text(it, style = MaterialTheme.typography.bodyMedium, maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
        }
    }
}

// ---- Shared with CallDetailScreen and IncomingCallsScreen (same feature) --------------

/** The banner every screen of this feature shows while it runs on sample data. */
@Composable
internal fun CallsPreviewBanner() {
    Surface(
        color = MaterialTheme.colorScheme.tertiaryContainer,
        contentColor = MaterialTheme.colorScheme.onTertiaryContainer,
        shape = MaterialTheme.shapes.medium,
        modifier = Modifier.fillMaxWidth(),
    ) {
        Text(str(R.string.preview_data_banner), style = MaterialTheme.typography.bodyMedium, modifier = Modifier.padding(12.dp))
    }
}

/** The customer's side of the call: who rang us, or whom the agent rang. */
internal fun callOtherNumber(direction: String, from: String?, to: String?): String? =
    (if (direction == "inbound") from else to)?.takeIf { it.isNotBlank() }

/** 125 -> "2:05"; an hour or more -> "1:02:05". */
internal fun formatCallDuration(seconds: Int): String {
    val s = seconds.coerceAtLeast(0)
    val h = s / 3600
    val m = (s % 3600) / 60
    val sec = s % 60
    return if (h > 0) "%d:%02d:%02d".format(h, m, sec) else "%d:%02d".format(m, sec)
}

@Composable
internal fun CallOutcomeLabel(outcome: String?) {
    if (outcome.isNullOrBlank()) return
    val text = when (outcome) {
        "completed" -> str(R.string.calls_outcome_completed)
        "no_answer" -> str(R.string.calls_outcome_no_answer)
        "busy" -> str(R.string.calls_outcome_busy)
        "failed" -> str(R.string.calls_outcome_failed)
        "transferred" -> str(R.string.calls_outcome_transferred)
        "voicemail" -> str(R.string.calls_outcome_voicemail)
        "in_progress" -> str(R.string.calls_outcome_in_progress)
        else -> humanize(outcome)
    }
    val (container, content) = when (outcome) {
        "failed" -> MaterialTheme.colorScheme.errorContainer to MaterialTheme.colorScheme.onErrorContainer
        "completed", "transferred" -> MaterialTheme.colorScheme.secondaryContainer to MaterialTheme.colorScheme.onSecondaryContainer
        else -> MaterialTheme.colorScheme.surfaceContainerHighest to MaterialTheme.colorScheme.onSurfaceVariant
    }
    StatusLabel(text, container = container, content = content)
}

/**
 * Sample calls shown while the call history routes are not deployed. Numbers are
 * placeholders; dialling them is switched off in preview.
 */
internal object CallsPreview {
    const val AGENT_ID = "sample-agent-front-desk"
    const val AGENT_NAME = "Front desk"

    private fun ago(minutes: Long): String = Instant.now().minus(minutes, ChronoUnit.MINUTES).toString()

    private data class Sample(val call: CallDto, val transcript: List<CallTurnDto>, val extracted: Map<String, Any?>, val actions: List<String>)

    private fun call(
        id: String, direction: String, number: String, agoMin: Long, secs: Int, outcome: String,
        summary: String, recording: Boolean, language: String, agent: String = AGENT_NAME,
    ) = CallDto(
        id = id,
        direction = direction,
        from_number = if (direction == "inbound") number else "+918047180000",
        to_number = if (direction == "inbound") "+919845000001" else number,
        agent_id = AGENT_ID,
        agent_name = agent,
        started_at = ago(agoMin),
        duration_seconds = secs,
        outcome = outcome,
        summary = summary,
        has_recording = recording,
        language = language,
    )

    private val samples: List<Sample> by lazy {
        listOf(
            Sample(
                call("sample-call-1", "inbound", "+919876500011", 18, 194, "completed",
                    "Wants 20 kg basmati rice delivered tomorrow morning; asked about price and delivery charge.", true, "hi"),
                listOf(
                    CallTurnDto("agent", "Namaste, Sharma General Store mein aapka swagat hai. Main dukaan ki AI sahayak hoon. Bataiye, main aapki kya madad kar sakti hoon?", 0.0),
                    CallTurnDto("caller", "Haan ji, mujhe basmati chawal chahiye tha. Bees kilo.", 7.5),
                    CallTurnDto("agent", "Zaroor. Hamare paas India Gate basmati hai, 25 kilo ka bag aur 10 kilo ke packet. Bees kilo ke liye do packet chalenge?", 12.0),
                    CallTurnDto("caller", "Haan, do packet theek hai. Kitne ka padega?", 21.3),
                    CallTurnDto("agent", "Ek packet Rs 1,150 ka hai, toh do packet Rs 2,300. Paanch kilometre ke andar delivery free hai.", 25.8),
                    CallTurnDto("caller", "Accha. Kal subah tak bhej doge? Main Laxmi Nagar mein hoon, gali number chaar.", 36.2),
                    CallTurnDto("agent", "Laxmi Nagar paanch kilometre ke andar hai. Kal subah das baje tak pahuncha denge. Kya main aapka naam aur poora pata likh loon?", 44.0),
                    CallTurnDto("caller", "Naam Ramesh Gupta. Makaan number 112, gali chaar, Laxmi Nagar.", 55.1),
                    CallTurnDto("agent", "Dhanyavaad Ramesh ji. Payment delivery par cash ya UPI se kar sakte hain. Kya aur kuch chahiye?", 63.4),
                    CallTurnDto("caller", "Ek litre sarson ka tel bhi daal dena.", 72.0),
                    CallTurnDto("agent", "Theek hai, ek litre sarson tel Rs 180. Kul Rs 2,480. Main yeh order dukaan ko bhej rahi hoon, aapko WhatsApp par confirmation aa jayega.", 76.5),
                    CallTurnDto("caller", "Bahut badhiya, shukriya.", 88.0),
                    CallTurnDto("agent", "Aapka din shubh ho, Ramesh ji. Namaste.", 90.2),
                ),
                mapOf(
                    "customer_name" to "Ramesh Gupta",
                    "items" to "Basmati rice 2 x 10 kg, mustard oil 1 litre",
                    "order_total" to "Rs 2,480",
                    "delivery_address" to "House 112, Gali 4, Laxmi Nagar",
                    "delivery_time" to "Tomorrow by 10 am",
                    "payment" to "Cash or UPI on delivery",
                ),
                listOf("Saved the order to Google Sheets", "Sent a WhatsApp confirmation to the caller"),
            ),
            Sample(
                call("sample-call-2", "inbound", "+919811200022", 95, 72, "completed",
                    "Asked shop timings on Sunday and whether the shop is open on the 1st.", true, "en"),
                listOf(
                    CallTurnDto("agent", "Hello, thank you for calling Sharma General Store. I am the shop's AI assistant. How can I help?", 0.0),
                    CallTurnDto("caller", "Are you open this Sunday?", 6.0),
                    CallTurnDto("agent", "Yes, on Sundays we are open from 9 am to 2 pm.", 9.4),
                    CallTurnDto("caller", "And on the first of January?", 14.0),
                    CallTurnDto("agent", "On 1 January the shop is open from 10 am to 6 pm.", 17.2),
                    CallTurnDto("caller", "Okay, thanks.", 22.0),
                ),
                mapOf("question" to "Opening hours on Sunday and 1 January"),
                emptyList(),
            ),
            Sample(
                call("sample-call-3", "outbound", "+919900300033", 180, 0, "no_answer",
                    "Reminder call for pending payment. Nobody picked up.", false, "hi"),
                emptyList(), emptyMap(), listOf("Will try again in 2 hours"),
            ),
            Sample(
                call("sample-call-4", "inbound", "+919845400044", 260, 151, "transferred",
                    "Customer upset about a damaged pressure cooker; wanted the owner. Passed to the owner's phone.", true, "hi"),
                listOf(
                    CallTurnDto("agent", "Namaste, main Sharma General Store ki AI sahayak hoon. Bataiye?", 0.0),
                    CallTurnDto("caller", "Kal jo cooker liya tha uska handle toota hua hai. Mujhe malik se baat karni hai.", 4.5),
                    CallTurnDto("agent", "Maaf kijiye, yeh nahi hona chahiye tha. Main abhi aapko dukaan ke malik se jod rahi hoon.", 12.0),
                ),
                mapOf("issue" to "Damaged pressure cooker handle", "wants" to "Replacement", "bought_on" to "Yesterday"),
                listOf("Passed the call to the owner"),
            ),
            Sample(
                call("sample-call-5", "outbound", "+919711500055", 1440, 98, "completed",
                    "Confirmed Diwali order pickup for Saturday 5 pm.", true, "en"),
                listOf(
                    CallTurnDto("agent", "Hello, this is the AI assistant from Sharma General Store, calling about your order. Is this a good time?", 0.0),
                    CallTurnDto("caller", "Yes, go ahead.", 6.2),
                    CallTurnDto("agent", "Your dry fruit gift boxes are ready. Can you pick them up on Saturday?", 8.0),
                    CallTurnDto("caller", "Saturday around 5 is fine.", 13.5),
                    CallTurnDto("agent", "Done, Saturday at 5 pm. We will keep them ready. Thank you.", 16.0),
                ),
                mapOf("pickup" to "Saturday 5 pm", "order" to "Dry fruit gift boxes"),
                listOf("Added the pickup to Google Calendar"),
            ),
            Sample(
                call("sample-call-6", "inbound", "+919650600066", 1600, 45, "voicemail",
                    "Left a message: wants a call back about bulk order for a wedding.", true, "hi"),
                listOf(CallTurnDto("caller", "Haan ji, shaadi ke liye thok mein saman chahiye, mujhe wapas call kijiye.", 0.0)),
                mapOf("wants" to "Call back about a bulk wedding order"),
                listOf("Sent you a WhatsApp alert"),
            ),
            Sample(
                call("sample-call-7", "outbound", "+919560700077", 2900, 0, "busy",
                    "Number was busy.", false, "hi"),
                emptyList(), emptyMap(), emptyList(),
            ),
            Sample(
                call("sample-call-8", "inbound", "+919999800088", 4300, 12, "failed",
                    "The call dropped before the caller spoke.", false, "en"),
                emptyList(), emptyMap(), emptyList(),
            ),
        )
    }

    val calls: List<CallDto> get() = samples.map { it.call }

    fun detail(id: String): CallDetailDto? = samples.firstOrNull { it.call.id == id }?.let { s ->
        val c = s.call
        CallDetailDto(
            id = c.id, direction = c.direction, from_number = c.from_number, to_number = c.to_number,
            agent_id = c.agent_id, agent_name = c.agent_name, started_at = c.started_at,
            duration_seconds = c.duration_seconds, outcome = c.outcome, summary = c.summary,
            has_recording = c.has_recording, language = c.language,
            transcript = s.transcript, extracted = s.extracted, actions = s.actions,
        )
    }
}
