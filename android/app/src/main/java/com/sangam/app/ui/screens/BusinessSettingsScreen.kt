package com.sangam.app.ui.screens

import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.Delete
import androidx.compose.material.icons.filled.FileDownload
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.sangam.app.network.ApiClient
import com.sangam.app.network.BusinessProfileUpdate
import com.sangam.app.network.DoNotCallDto
import com.sangam.app.network.DoNotCallRequest
import com.sangam.app.ui.components.PrimaryButton
import com.sangam.app.ui.components.SecondaryButton
import com.sangam.app.ui.components.TertiaryButton
import com.sangam.app.ui.theme.SangamCrimson
import com.sangam.app.ui.theme.SangamMuted
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import retrofit2.HttpException

/**
 * Business profile and India calling rules in one place: name and GSTIN, the
 * TRAI ids promotional campaigns need, how long call transcripts are kept
 * (DPDP), and the do-not-call list, including "forget this person".
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun BusinessSettingsScreen(onBack: () -> Unit = {}) {
    val scope = rememberCoroutineScope()
    var loading by remember { mutableStateOf(true) }
    var loadError by remember { mutableStateOf<String?>(null) }

    var name by remember { mutableStateOf("") }
    var gstin by remember { mutableStateOf("") }
    var dlt by remember { mutableStateOf("") }
    var callerId by remember { mutableStateOf("") }
    var retention by remember { mutableStateOf(90) }
    var saving by remember { mutableStateOf(false) }
    var saveMessage by remember { mutableStateOf<String?>(null) }

    var blocked by remember { mutableStateOf<List<DoNotCallDto>>(emptyList()) }
    var newNumber by remember { mutableStateOf("") }
    var erase by remember { mutableStateOf(false) }
    var dncBusy by remember { mutableStateOf(false) }
    var dncMessage by remember { mutableStateOf<String?>(null) }

    suspend fun load() {
        loading = true
        loadError = null
        try {
            val b = ApiClient.businessApi.myBusiness()
            name = b.business_name
            gstin = b.gstin.orEmpty()
            dlt = b.dlt_entity_id.orEmpty()
            callerId = b.caller_id.orEmpty()
            retention = b.retention_days ?: 90
            blocked = ApiClient.businessApi.doNotCall()
        } catch (e: Exception) {
            loadError = serverMessage(e, "load your business profile")
        }
        loading = false
    }

    LaunchedEffect(Unit) { load() }

    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text("Business and calling rules") },
                navigationIcon = {
                    IconButton(onClick = onBack) {
                        Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back")
                    }
                },
            )
        },
    ) { padding ->
        if (loading) {
            Box(Modifier.fillMaxSize().padding(padding), contentAlignment = Alignment.Center) {
                CircularProgressIndicator()
            }
            return@Scaffold
        }
        LazyColumn(
            modifier = Modifier.fillMaxSize().padding(padding),
            contentPadding = PaddingValues(16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            loadError?.let { msg ->
                item {
                    Text(msg, color = SangamCrimson)
                    TertiaryButton(onClick = { scope.launch { load() } }) { Text("Try again") }
                }
            }

            item { SectionTitle("Business") }
            item {
                OutlinedTextField(
                    value = name, onValueChange = { name = it.take(120) },
                    label = { Text("Business name") }, singleLine = true, modifier = Modifier.fillMaxWidth(),
                )
            }
            item {
                OutlinedTextField(
                    value = gstin, onValueChange = { gstin = it.uppercase().filter { c -> c.isLetterOrDigit() }.take(15) },
                    label = { Text("GSTIN (optional)") }, singleLine = true,
                    supportingText = { Text("15 characters, such as 29ABCDE1234F1Z5") },
                    modifier = Modifier.fillMaxWidth(),
                )
            }

            item { SectionTitle("TRAI registration") }
            item {
                Text(
                    "Needed only for promotional campaigns (offers, sales). Service calls such as reminders " +
                        "and follow-ups do not need it. Find these on your DLT portal (Jio, Airtel, Vi or BSNL).",
                    style = MaterialTheme.typography.bodySmall, color = SangamMuted,
                )
            }
            item {
                OutlinedTextField(
                    value = dlt, onValueChange = { dlt = it.filter(Char::isDigit).take(19) },
                    label = { Text("DLT principal entity id") }, singleLine = true,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                    modifier = Modifier.fillMaxWidth(),
                )
            }
            item {
                OutlinedTextField(
                    value = callerId, onValueChange = { callerId = it.filter(Char::isDigit).take(12) },
                    label = { Text("Caller id (140 or 1600 series)") }, singleLine = true,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Phone),
                    modifier = Modifier.fillMaxWidth(),
                )
            }

            item { SectionTitle("Keep call transcripts for") }
            item {
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    listOf(30, 90, 180, 365).forEach { days ->
                        FilterChip(
                            selected = retention == days,
                            onClick = { retention = days },
                            label = { Text(if (days < 365) "$days days" else "1 year") },
                            leadingIcon = if (retention == days) {
                                { Icon(Icons.Default.Check, contentDescription = null, modifier = Modifier.size(18.dp)) }
                            } else null,
                        )
                    }
                }
                Text(
                    "Older transcripts are deleted automatically (DPDP Act). Call outcomes stay.",
                    style = MaterialTheme.typography.bodySmall, color = SangamMuted,
                )
            }
            item {
                PrimaryButton(
                    onClick = {
                        saving = true
                        saveMessage = null
                        scope.launch {
                            saveMessage = try {
                                ApiClient.businessApi.updateBusiness(
                                    BusinessProfileUpdate(
                                        business_name = name.trim().takeIf { it.length >= 2 },
                                        gstin = gstin.trim(),
                                        dlt_entity_id = dlt.trim(),
                                        caller_id = callerId.trim(),
                                        retention_days = retention,
                                    )
                                )
                                "Saved."
                            } catch (e: Exception) {
                                serverMessage(e, "save")
                            }
                            saving = false
                        }
                    },
                    enabled = !saving,
                    modifier = Modifier.fillMaxWidth(),
                ) { Text(if (saving) "Saving" else "Save") }
                saveMessage?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = SangamMuted) }
            }

            item { SectionTitle("Do-not-call list") }
            item {
                Text(
                    "Numbers here are never called by your agent or campaigns. People who say " +
                        "\"stop calling\" on a call are added automatically.",
                    style = MaterialTheme.typography.bodySmall, color = SangamMuted,
                )
            }
            item {
                OutlinedTextField(
                    value = newNumber, onValueChange = { newNumber = it.filter { c -> c.isDigit() || c == '+' || c == ' ' }.take(16) },
                    label = { Text("Phone number") }, placeholder = { Text("98765 43210") }, singleLine = true,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Phone),
                    modifier = Modifier.fillMaxWidth(),
                )
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Checkbox(checked = erase, onCheckedChange = { erase = it })
                    Text(
                        "Also delete everything we hold about this person (transcripts, name, notes)",
                        style = MaterialTheme.typography.bodyMedium,
                    )
                }
                SecondaryButton(
                    onClick = {
                        dncBusy = true
                        dncMessage = null
                        scope.launch {
                            dncMessage = try {
                                val r = ApiClient.businessApi.addDoNotCall(DoNotCallRequest(newNumber.trim(), erase))
                                newNumber = ""
                                blocked = ApiClient.businessApi.doNotCall()
                                if (erase) "Blocked ${r.phone}. Deleted data from ${r.calls_erased} call(s)." else "Blocked ${r.phone}."
                            } catch (e: Exception) {
                                serverMessage(e, "add that number")
                            }
                            erase = false
                            dncBusy = false
                        }
                    },
                    enabled = !dncBusy && newNumber.count(Char::isDigit) >= 10,
                    modifier = Modifier.fillMaxWidth(),
                ) { Text("Block number") }
                dncMessage?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = SangamMuted) }
            }
            if (blocked.isEmpty()) {
                item { Text("No blocked numbers yet.", color = SangamMuted) }
            }
            items(blocked, key = { it.id }) { entry ->
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f)) {
                        Text(entry.phone, fontWeight = FontWeight.Bold)
                        Text(
                            when (entry.reason) {
                                "opted_out" -> "Asked to stop on a call"
                                "erased" -> "Asked to be forgotten"
                                "manual" -> "Added by you"
                                else -> entry.reason.replace('_', ' ')
                            } + " · " + formatLocalTime(entry.created_at),
                            style = MaterialTheme.typography.bodySmall, color = SangamMuted,
                        )
                    }
                    if (entry.reason == "manual") {
                        IconButton(onClick = {
                            scope.launch {
                                try {
                                    ApiClient.businessApi.removeDoNotCall(entry.id)
                                    blocked = blocked.filterNot { it.id == entry.id }
                                } catch (e: Exception) {
                                    dncMessage = serverMessage(e, "remove that number")
                                }
                            }
                        }) {
                            Icon(Icons.Default.Delete, contentDescription = "Unblock ${entry.phone}")
                        }
                    }
                }
            }
            item { Spacer(Modifier.height(24.dp)) }
        }
    }
}

@Composable
private fun SectionTitle(text: String) {
    Text(text, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
}

/**
 * Save a campaign's results as a CSV the owner can open in Excel or Sheets,
 * through the system "save as" sheet (no storage permission needed).
 */
@Composable
fun ExportResultsButton(campaignId: String, campaignName: String, modifier: Modifier = Modifier) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var message by remember { mutableStateOf<String?>(null) }
    val launcher = rememberLauncherForActivityResult(ActivityResultContracts.CreateDocument("text/csv")) { uri ->
        if (uri == null) return@rememberLauncherForActivityResult
        scope.launch {
            message = try {
                withContext(Dispatchers.IO) {
                    ApiClient.businessApi.exportCampaign(campaignId).use { body ->
                        context.contentResolver.openOutputStream(uri)?.use { out -> body.byteStream().copyTo(out) }
                            ?: error("no output")
                    }
                }
                "Saved."
            } catch (e: Exception) {
                serverMessage(e, "export the results")
            }
        }
    }
    Column(modifier) {
        SecondaryButton(
            onClick = {
                val safe = campaignName.map { if (it.isLetterOrDigit()) it else '-' }.joinToString("").take(40).trim('-')
                launcher.launch("${safe.ifBlank { "campaign" }}-results.csv")
            },
            modifier = Modifier.fillMaxWidth(),
        ) {
            Icon(Icons.Default.FileDownload, contentDescription = null)
            Spacer(Modifier.width(8.dp))
            Text("Export results (CSV)")
        }
        message?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = SangamMuted) }
    }
}

/** The server's own explanation for a refusal (409/422), else a plain fallback. */
private fun serverMessage(e: Exception, action: String): String {
    if (e is HttpException) {
        val body = try { e.response()?.errorBody()?.string() } catch (_: Exception) { null }
        if (body != null) {
            Regex("\"detail\"\\s*:\\s*\"([^\"]+)\"").find(body)?.let { return it.groupValues[1] }
            // FastAPI validation errors: {"detail":[{"msg":"Value error, ..."}]}
            Regex("\"msg\"\\s*:\\s*\"(?:Value error, )?([^\"]+)\"").find(body)?.let { return it.groupValues[1] }
        }
    }
    return com.sangam.app.ui.components.friendlyError(e, action)
}

/** A server timestamp (UTC, with or without zone) in the phone's own time, like "5 Dec, 6:00 pm". */
private fun formatLocalTime(raw: String?): String {
    if (raw.isNullOrBlank()) return ""
    return try {
        val instant = if (raw.endsWith("Z") || Regex("[+-]\\d{2}:\\d{2}$").containsMatchIn(raw)) {
            java.time.OffsetDateTime.parse(raw).toInstant()
        } else {
            java.time.LocalDateTime.parse(raw).toInstant(java.time.ZoneOffset.UTC)
        }
        java.time.format.DateTimeFormatter.ofPattern("d MMM, h:mm a")
            .withZone(java.time.ZoneId.systemDefault())
            .format(instant)
    } catch (_: Exception) {
        raw.take(16).replace('T', ' ')
    }
}
