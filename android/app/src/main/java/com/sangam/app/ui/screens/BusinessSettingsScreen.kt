package com.sangam.app.ui.screens

import com.sangam.app.R
import com.sangam.app.ui.components.displayPhone
import com.sangam.app.ui.components.str
import com.sangam.app.ui.components.FitText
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
@OptIn(ExperimentalMaterial3Api::class, ExperimentalLayoutApi::class)
@Composable
fun BusinessSettingsScreen(onBack: () -> Unit = {}) {
    val scope = rememberCoroutineScope()
    var loading by remember { mutableStateOf(true) }
    var loadError by remember { mutableStateOf<String?>(null) }

    var name by remember { mutableStateOf("") }
    var gstin by remember { mutableStateOf("") }
    var dlt by remember { mutableStateOf("") }
    var profile by remember { mutableStateOf<com.sangam.app.network.BusinessProfileDto?>(null) }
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
            profile = b
            name = b.business_name
            gstin = b.gstin.orEmpty()
            dlt = b.dlt_entity_id.orEmpty()
            callerId = b.caller_id.orEmpty()
            retention = b.retention_days ?: 90
            blocked = ApiClient.businessApi.doNotCall()
        } catch (e: Exception) {
            loadError = serverMessage(e, str(R.string.bs_load_profile))
        }
        loading = false
    }

    LaunchedEffect(Unit) { load() }

    Scaffold(
        topBar = {
            TopAppBar(
                title = { FitText(str(R.string.bs_title)) },
                navigationIcon = {
                    IconButton(onClick = onBack) {
                        Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = str(R.string.back))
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
                    TertiaryButton(onClick = { scope.launch { load() } }) { Text(str(R.string.try_again)) }
                }
            }

            profile?.let { business ->
                item {
                    OwnerPanel(str(R.string.owner_billing), business.business_name) {
                        val status = when (business.plan_status) {
                            "active" -> str(R.string.active)
                            "expired" -> str(R.string.owner_expired)
                            "none" -> str(R.string.inactive)
                            else -> "—"
                        }
                        Text(listOfNotNull(business.plan_id?.replaceFirstChar { it.uppercase() }, status).joinToString(" · "))
                        business.total_minutes_consumed?.let {
                            OwnerMetric(str(R.string.owner_minutes), java.text.NumberFormat.getNumberInstance().format(it),
                                Modifier.fillMaxWidth())
                        }
                    }
                }
            }
            if (profile == null) return@LazyColumn
            item { SectionTitle(str(R.string.bs_business)) }
            item {
                OutlinedTextField(
                    value = name, onValueChange = { name = it.take(120) },
                    label = { Text(str(R.string.bs_business_name)) }, singleLine = true, modifier = Modifier.fillMaxWidth(),
                )
            }
            item {
                OutlinedTextField(
                    value = gstin, onValueChange = { gstin = it.uppercase().filter { c -> c.isLetterOrDigit() }.take(15) },
                    label = { Text(str(R.string.bs_gstin_optional)) }, singleLine = true,
                    supportingText = { Text(str(R.string.bs_gstin_hint)) },
                    modifier = Modifier.fillMaxWidth(),
                )
            }

            item { SectionTitle(str(R.string.bs_trai_registration)) }
            item {
                Text(
                    str(R.string.bs_trai_explainer),
                    style = MaterialTheme.typography.bodySmall, color = SangamMuted,
                )
            }
            item {
                OutlinedTextField(
                    value = dlt, onValueChange = { dlt = it.filter(Char::isDigit).take(19) },
                    label = { Text(str(R.string.bs_dlt_entity_id)) }, singleLine = true,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                    modifier = Modifier.fillMaxWidth(),
                )
            }
            item {
                OutlinedTextField(
                    value = callerId, onValueChange = { callerId = it.filter(Char::isDigit).take(12) },
                    label = { Text(str(R.string.bs_caller_id)) }, singleLine = true,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Phone),
                    modifier = Modifier.fillMaxWidth(),
                )
            }

            item { SectionTitle(str(R.string.bs_keep_transcripts_for)) }
            item {
                FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    listOf(30, 90, 180, 365).forEach { days ->
                        FilterChip(
                            selected = retention == days,
                            onClick = { retention = days },
                            label = { Text(if (days < 365) str(R.string.bs_n_days, days) else str(R.string.bs_one_year)) },
                            leadingIcon = if (retention == days) {
                                { Icon(Icons.Default.Check, contentDescription = null, modifier = Modifier.size(18.dp)) }
                            } else null,
                        )
                    }
                }
                Text(
                    str(R.string.bs_transcripts_explainer),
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
                                if (name.trim().length >= 2) profile = profile?.copy(business_name = name.trim())
                                str(R.string.bs_saved)
                            } catch (e: Exception) {
                                serverMessage(e, str(R.string.bs_save_action))
                            }
                            saving = false
                        }
                    },
                    enabled = !saving && name.trim().length >= 2,
                    modifier = Modifier.fillMaxWidth(),
                ) { Text(if (saving) str(R.string.bs_saving) else str(R.string.bs_save)) }
                saveMessage?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = SangamMuted) }
            }

            item { SectionTitle(str(R.string.bs_dnc_list)) }
            item {
                Text(
                    str(R.string.bs_dnc_explainer),
                    style = MaterialTheme.typography.bodySmall, color = SangamMuted,
                )
            }
            item {
                OutlinedTextField(
                    value = newNumber, onValueChange = { newNumber = it.filter { c -> c.isDigit() || c == '+' || c == ' ' }.take(16) },
                    label = { Text(str(R.string.bs_phone_number)) }, placeholder = { Text("98765 43210") }, singleLine = true,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Phone),
                    modifier = Modifier.fillMaxWidth(),
                )
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Checkbox(checked = erase, onCheckedChange = { erase = it })
                    Text(
                        str(R.string.bs_also_erase),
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
                                if (erase) str(R.string.bs_blocked_erased, displayPhone(r.phone), r.calls_erased) else str(R.string.bs_blocked, displayPhone(r.phone))
                            } catch (e: Exception) {
                                serverMessage(e, str(R.string.bs_add_number_action))
                            }
                            erase = false
                            dncBusy = false
                        }
                    },
                    enabled = !dncBusy && newNumber.count(Char::isDigit) >= 10,
                    modifier = Modifier.fillMaxWidth(),
                ) { Text(str(R.string.bs_block_number)) }
                dncMessage?.let { Text(it, style = MaterialTheme.typography.bodySmall, color = SangamMuted) }
            }
            if (blocked.isEmpty()) {
                item { Text(str(R.string.bs_no_blocked), color = SangamMuted) }
            }
            items(blocked, key = { it.id }) { entry ->
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f)) {
                        Text(displayPhone(entry.phone), fontWeight = FontWeight.Bold)
                        Text(
                            when (entry.reason) {
                                "opted_out" -> str(R.string.bs_reason_opted_out)
                                "erased" -> str(R.string.bs_reason_erased)
                                "manual" -> str(R.string.bs_reason_manual)
                                else -> entry.reason.replace('_', ' ')
                            } + " · " + com.sangam.app.util.ServerTime.label(entry.created_at),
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
                                    dncMessage = serverMessage(e, str(R.string.bs_remove_number_action))
                                }
                            }
                        }) {
                            Icon(Icons.Default.Delete, contentDescription = str(R.string.bs_unblock, displayPhone(entry.phone)))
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
    HorizontalDivider(Modifier.padding(vertical = 8.dp))
    Text(text, style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.Bold)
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
                str(R.string.bs_saved)
            } catch (e: Exception) {
                serverMessage(e, str(R.string.bs_export_action))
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
            Text(str(R.string.bs_export_results))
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
