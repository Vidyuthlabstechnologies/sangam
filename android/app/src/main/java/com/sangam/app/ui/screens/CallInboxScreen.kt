package com.sangam.app.ui.screens

import com.sangam.app.ui.components.displayPhone
import com.sangam.app.ui.components.nativeLanguageName
import com.sangam.app.ui.components.str
import com.sangam.app.network.PhoneNumbers
import com.sangam.app.util.csvRow

import com.sangam.app.ui.components.SecondaryButton
import com.sangam.app.ui.components.PrimaryButton
import android.content.Intent
import android.media.MediaPlayer
import android.net.Uri
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Image
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.rememberScrollState
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextOverflow
import com.sangam.app.ui.components.BackButton
import com.sangam.app.ui.components.ErrorState
import com.sangam.app.ui.components.friendlyError
import com.sangam.app.R
import com.sangam.app.network.ApiClient
import com.sangam.app.ui.theme.*
import kotlinx.coroutines.launch

data class CallLeadItem(
    val id: String,
    val callerName: String,
    val callerPhone: String,
    val service: String,
    val language: String,
    val urgency: String,
    val notes: String,
    val preferredTime: String,
    val status: String,
    val audioAsset: String,
)

@OptIn(ExperimentalMaterial3Api::class, ExperimentalLayoutApi::class)
@Composable
fun CallInboxScreen(
    onBack: () -> Unit = {},
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()

    var selectedFilter by remember { mutableStateOf("all") }
    var searchQuery by remember { mutableStateOf("") }
    var playingAsset by remember { mutableStateOf<String?>(null) }
    var mediaPlayer by remember { mutableStateOf<MediaPlayer?>(null) }
    var loading by remember { mutableStateOf(true) }
    var loadError by remember { mutableStateOf<String?>(null) }
    var lineLabel by remember { mutableStateOf(str(R.string.your_calls)) }

    val leads = remember { mutableStateListOf<CallLeadItem>() }

    DisposableEffect(Unit) {
        onDispose {
            mediaPlayer?.release()
        }
    }

    fun playAssetSample(assetPath: String) {
        try {
            mediaPlayer?.release()
            if (playingAsset == assetPath) {
                playingAsset = null
                return
            }
            val afd = context.assets.openFd(assetPath)
            val mp = MediaPlayer().apply {
                setDataSource(afd.fileDescriptor, afd.startOffset, afd.length)
                afd.close()
                prepare()
                setOnCompletionListener { playingAsset = null }
                start()
            }
            mediaPlayer = mp
            playingAsset = assetPath
        } catch (_: Exception) {
            playingAsset = null
        }
    }

    var reloadKey by remember { mutableStateOf(0) }
    var actionError by remember { mutableStateOf<String?>(null) }

    LaunchedEffect(reloadKey) {
        loading = true
        try {
            val business = ApiClient.onboardingApi.getMyBusiness()
            val name = business["business_name"]?.toString()?.takeIf { it.isNotBlank() }
            val phone = business["assigned_did"]?.toString()?.takeIf { it.isNotBlank() }
            lineLabel = listOfNotNull(phone?.let(::displayPhone), name).joinToString(" · ").ifBlank { str(R.string.your_calls) }
        } catch (_: Exception) { }
        try {
            val remote = ApiClient.onboardingApi.listCallbacks()
            leads.clear()
            remote.forEach { row ->
                val id = row["id"]?.toString() ?: return@forEach
                leads.add(
                    CallLeadItem(
                        id = id,
                        callerName = row["caller_name"]?.toString()?.ifBlank { null } ?: str(R.string.caller),
                        callerPhone = row["caller_phone"]?.toString().orEmpty(),
                        service = row["service"]?.toString().orEmpty(),
                        language = row["language"]?.toString().orEmpty(),
                        urgency = row["urgency"]?.toString() ?: "normal",
                        notes = row["notes"]?.toString().orEmpty(),
                        preferredTime = row["preferred_time"]?.toString().orEmpty(),
                        status = row["status"]?.toString() ?: "new",
                        audioAsset = "",
                    )
                )
            }
            loadError = null
        } catch (e: Exception) {
            loadError = friendlyError(e, str(R.string.load_your_calls))
        }
        loading = false
    }

    val filteredLeads = leads.filter { item ->
        val matchesFilter = selectedFilter == "all" || item.status == selectedFilter
        val matchesQuery = searchQuery.isBlank() ||
            item.callerName.contains(searchQuery, ignoreCase = true) ||
            item.callerPhone.contains(searchQuery) ||
            item.notes.contains(searchQuery, ignoreCase = true)
        matchesFilter && matchesQuery
    }

    Scaffold(
        topBar = {
            TopAppBar(
                title = {
                    Column {
                        Text(str(R.string.call_inbox), style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.Bold, maxLines = 1)
                        Text(lineLabel, style = MaterialTheme.typography.bodySmall, color = SangamZinc, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    }
                },
                navigationIcon = { BackButton(onBack) },
                actions = {
                    IconButton(
                        enabled = filteredLeads.isNotEmpty(),
                        onClick = {
                            val csv = buildString {
                                appendLine("Caller Name,Phone,Service,Language,Urgency,Preferred Time,Status,Notes")
                                filteredLeads.forEach {
                                    // Escaped: these fields hold what callers said, and must not run as formulas.
                                    appendLine(csvRow(it.callerName, it.callerPhone, it.service, it.language, it.urgency, it.preferredTime, it.status, it.notes))
                                }
                            }
                            val share = Intent(Intent.ACTION_SEND).apply {
                                type = "text/csv"
                                putExtra(Intent.EXTRA_SUBJECT, str(R.string.sangamitra_ai_call_leads_export))
                                putExtra(Intent.EXTRA_TEXT, csv)
                            }
                            context.startActivity(Intent.createChooser(share, str(R.string.export_leads_csv)))
                        }
                    ) {
                        Icon(Icons.Default.Share, contentDescription = str(R.string.share_calls_as_a_spreadsheet))
                    }
                },
                colors = TopAppBarDefaults.topAppBarColors(containerColor = SangamPureWhite),
            )
        },
        containerColor = SangamPureWhite,
    ) { padding ->
        LazyColumn(
            modifier = Modifier
                .fillMaxSize()
                .padding(padding)
                .padding(horizontal = 16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            if (!loading && leads.isNotEmpty()) {
                item {
                    OwnerPanel(str(R.string.your_calls), str(R.string.all, leads.size)) {
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            OwnerMetric(str(R.string.label_new), leads.count { it.status == "new" }.toString(), Modifier.weight(1f))
                            OwnerMetric(str(R.string.contacted), leads.count { it.status == "contacted" }.toString(), Modifier.weight(1f))
                        }
                    }
                }
            }
            actionError?.let { msg ->
                item {
                    Text(
                        msg,
                        color = MaterialTheme.colorScheme.error,
                        style = MaterialTheme.typography.bodyMedium,
                        modifier = Modifier.semantics { liveRegion = LiveRegionMode.Polite },
                    )
                }
            }
            item {
                OutlinedTextField(
                    value = searchQuery,
                    onValueChange = { searchQuery = it },
                    shape = RoundedCornerShape(16.dp),
                    label = { Text(str(R.string.search_name_phone_or_notes)) },
                    leadingIcon = { Icon(Icons.Default.Search, contentDescription = null) },
                    modifier = Modifier.fillMaxWidth(),
                    singleLine = true,
                )
            }

            item {
                FlowRow(
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    listOf("all" to str(R.string.all, leads.size), "new" to str(R.string.label_new), "contacted" to str(R.string.contacted), "closed" to str(R.string.closed)).forEach { (key, label) ->
                        FilterChip(
                            selected = selectedFilter == key,
                            onClick = { selectedFilter = key },
                            colors = FilterChipDefaults.filterChipColors(selectedContainerColor = OwnerInk,
                                selectedLabelColor = SangamPureWhite),
                            label = { Text(label) },
                        )
                    }
                }
            }

            if (loading) {
                item {
                    Box(Modifier.fillMaxWidth().padding(24.dp), contentAlignment = Alignment.Center) {
                        CircularProgressIndicator()
                    }
                }
            } else if (loadError != null && leads.isEmpty()) {
                item { ErrorState(loadError!!, onRetry = { reloadKey++ }) }
            } else if (filteredLeads.isEmpty()) {
                item {
                    Column(
                        modifier = Modifier
                            .fillMaxWidth()
                            .padding(vertical = 40.dp),
                        horizontalAlignment = Alignment.CenterHorizontally,
                        verticalArrangement = Arrangement.spacedBy(16.dp),
                    ) {
                        Image(
                            painter = painterResource(R.drawable.mascot_kite_idle),
                            contentDescription = null,
                            modifier = Modifier.size(110.dp),
                            contentScale = ContentScale.Fit,
                        )
                        Text(
                            if (leads.isEmpty()) str(R.string.no_calls_yet) else str(R.string.no_calls_match),
                            style = MaterialTheme.typography.titleMedium,
                            fontWeight = FontWeight.Bold,
                            color = SangamObsidian,
                        )
                        Text(
                            if (leads.isEmpty()) {
                                str(R.string.when_your_agent_takes_a_call)
                            } else {
                                str(R.string.try_a_different_search_or_filter)
                            },
                            style = MaterialTheme.typography.bodyMedium,
                            color = SangamMuted,
                            textAlign = TextAlign.Center,
                            modifier = Modifier.padding(horizontal = 24.dp),
                        )
                    }
                }
            }

            items(filteredLeads, key = { it.id }) { lead ->
                OutlinedCard(
                    colors = CardDefaults.outlinedCardColors(containerColor = SangamPureWhite),
                    border = BorderStroke(1.dp, if (lead.urgency == "urgent") SangamObsidian else SangamBorder),
                ) {
                    Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.SpaceBetween,
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Column(Modifier.weight(1f)) {
                                Text(lead.callerName, style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.Bold, maxLines = 2, overflow = TextOverflow.Ellipsis)
                                Text(
                                    listOf(displayPhone(lead.callerPhone), nativeLanguageName(lead.language)).filter { it.isNotBlank() }.joinToString(" · "),
                                    style = MaterialTheme.typography.bodyMedium,
                                    color = SangamMuted,
                                )
                            }
                            // Only urgent calls get a tag; "NORMAL" on every card was noise.
                            if (lead.urgency.equals("urgent", true)) {
                                Surface(color = SangamObsidian, shape = RoundedCornerShape(8.dp)) {
                                    Text(
                                        str(R.string.urgent),
                                        color = SangamPureWhite,
                                        style = MaterialTheme.typography.labelLarge,
                                        modifier = Modifier.padding(horizontal = 10.dp, vertical = 5.dp),
                                    )
                                }
                            }
                        }

                        Text(lead.notes, style = MaterialTheme.typography.bodyMedium, color = SangamObsidian)

                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.SpaceBetween,
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Text(
                                if (lead.preferredTime.isNotBlank()) str(R.string.call_back, lead.preferredTime) else str(R.string.no_callback_time_given),
                                style = MaterialTheme.typography.bodySmall,
                                color = SangamZinc,
                                modifier = Modifier.weight(1f),
                            )
                            Text(when (lead.status) { "new" -> str(R.string.label_new); "contacted" -> str(R.string.contacted); "closed" -> str(R.string.closed); else -> lead.status.replaceFirstChar { it.uppercase() } }, style = MaterialTheme.typography.labelLarge)
                        }

                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            PrimaryButton(
                                onClick = {
                                    val dial = Intent(Intent.ACTION_DIAL, Uri.parse("tel:" + Uri.encode(lead.callerPhone)))
                                    // Tablets and some work profiles have no dialer; that must not crash the app.
                                    try {
                                        context.startActivity(dial)
                                    } catch (_: android.content.ActivityNotFoundException) {
                                        actionError = str(R.string.device_cannot_call_number, displayPhone(lead.callerPhone))
                                    }
                                },
                                colors = ButtonDefaults.buttonColors(containerColor = SangamObsidian),
                                modifier = Modifier.weight(1f),
                                contentPadding = PaddingValues(horizontal = 8.dp),
                            ) {
                                Icon(Icons.Default.Call, contentDescription = null, modifier = Modifier.size(16.dp))
                                Spacer(Modifier.width(4.dp))
                                Text(str(R.string.call))
                            }

                            SecondaryButton(
                                onClick = {
                                    // "site_visit" is the backend's id; "Caller" is our placeholder, not a name.
                                    val name = lead.callerName.takeIf { it.isNotBlank() && it != "Caller" }
                                    val topic = lead.service.replace('_', ' ').takeIf { it.isNotBlank() && it != "unclear" }
                                    val text = when {
                                        name != null && topic != null -> str(R.string.hello_following_up_on_your_enquiry, name, topic)
                                        topic != null -> str(R.string.wa_follow_up_topic, topic)
                                        name != null -> str(R.string.wa_follow_up_named, name)
                                        else -> str(R.string.wa_follow_up_plain)
                                    }
                                    val digits = PhoneNumbers.toE164(lead.callerPhone)?.removePrefix("+")
                                        ?: lead.callerPhone.filter { it.isDigit() }
                                    val wa = Intent(Intent.ACTION_VIEW, Uri.parse("https://wa.me/$digits?text=" + Uri.encode(text)))
                                    try {
                                        context.startActivity(wa)
                                    } catch (_: android.content.ActivityNotFoundException) {
                                        actionError = str(R.string.err_install_whatsapp)
                                    }
                                },
                                border = BorderStroke(1.dp, SangamObsidian),
                                modifier = Modifier.weight(1f),
                                contentPadding = PaddingValues(horizontal = 8.dp),
                            ) {
                                Icon(Icons.Default.Send, contentDescription = null, modifier = Modifier.size(16.dp))
                                Spacer(Modifier.width(4.dp))
                                Text(str(R.string.whatsapp), maxLines = 1, softWrap = false)
                            }

                            if (lead.audioAsset.isNotBlank()) {
                                SecondaryButton(
                                    onClick = { playAssetSample(lead.audioAsset) },
                                    border = BorderStroke(1.dp, SangamBorder),
                                ) {
                                    Icon(
                                        if (playingAsset == lead.audioAsset) Icons.Default.Stop else Icons.Default.PlayArrow,
                                        contentDescription = null,
                                        modifier = Modifier.size(16.dp),
                                    )
                                    Spacer(Modifier.width(4.dp))
                                    Text(if (playingAsset == lead.audioAsset) str(R.string.stop) else str(R.string.listen))
                                }
                            }
                        }

                        // Wraps instead of clipping "Mark closed" off the edge on small phones.
                        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            listOf("new" to str(R.string.label_new), "contacted" to str(R.string.contacted), "closed" to str(R.string.closed))
                                .filter { it.first != lead.status }
                                .forEach { (st, title) ->
                                AssistChip(
                                    onClick = {
                                        scope.launch {
                                            try {
                                                ApiClient.onboardingApi.updateCallbackStatus(lead.id, mapOf("status" to st))
                                                val idx = leads.indexOfFirst { it.id == lead.id }
                                                if (idx >= 0) {
                                                    leads[idx] = leads[idx].copy(status = st)
                                                }
                                            } catch (e: Exception) {
                                                actionError = friendlyError(e, str(R.string.update_this_call))
                                            }
                                        }
                                    },
                                    label = { Text(str(R.string.mark, title).lowercase().replaceFirstChar { it.uppercase() }) },
                                )
                            }
                        }
                    }
                }
            }
            item { Spacer(Modifier.height(24.dp)) }
        }
    }
}

