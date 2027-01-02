package com.sangam.app.ui.screens

import com.sangam.app.R
import android.content.ActivityNotFoundException
import android.content.Context
import android.content.Intent
import android.net.Uri
import androidx.compose.foundation.background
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
import androidx.compose.foundation.layout.sizeIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.ElevatedCard
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedCard
import androidx.compose.material3.Scaffold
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
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LifecycleEventEffect
import com.sangam.app.network.ApiClient
import com.sangam.app.network.ConnectorActionDto
import com.sangam.app.network.ConnectorActivityDto
import com.sangam.app.network.ConnectorDto
import com.sangam.app.network.isNotDeployedYet
import com.sangam.app.ui.components.BackButton
import com.sangam.app.ui.components.ErrorState
import com.sangam.app.ui.components.FitText
import com.sangam.app.ui.components.PrimaryButton
import com.sangam.app.ui.components.SecondaryButton
import com.sangam.app.ui.components.StatusLabel
import com.sangam.app.ui.components.TertiaryButton
import com.sangam.app.ui.components.friendlyError
import com.sangam.app.ui.components.humanize
import com.sangam.app.ui.components.str
import com.sangam.app.util.ServerTime
import kotlinx.coroutines.launch
import retrofit2.HttpException

/** The apps most shops ask for, shown first in this order. */
private val PRIORITY_SLUGS = listOf("googlecalendar", "googlesheets", "whatsapp", "zoho", "hubspot", "shopify")

/** The status the server sent, or one worked out from the older `connected` flag. */
private fun ConnectorDto.state(): String = status ?: if (connected) "active" else "not_connected"

/**
 * Composio connectors: the apps the agent can use during and after a call (book an
 * appointment, add a row, send a WhatsApp message). Connecting opens the app's own sign-in
 * page in the browser; when the owner comes back, pending ones are checked with the server.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ConnectorsScreen(onBack: () -> Unit) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()

    var connectors by remember { mutableStateOf<List<ConnectorDto>>(emptyList()) }
    var activity by remember { mutableStateOf<List<ConnectorActivityDto>>(emptyList()) }
    var activityPreview by remember { mutableStateOf(false) }
    var loading by remember { mutableStateOf(true) }
    var error by remember { mutableStateOf<String?>(null) }
    var actionError by remember { mutableStateOf<String?>(null) }
    var preview by remember { mutableStateOf(false) }
    var busySlug by remember { mutableStateOf<String?>(null) }
    var disconnectTarget by remember { mutableStateOf<ConnectorDto?>(null) }
    var reload by remember { mutableIntStateOf(0) }

    fun replace(updated: ConnectorDto) {
        connectors = connectors.map { if (it.slug == updated.slug) updated else it }
    }

    suspend fun loadActivity() {
        try {
            activity = ApiClient.productApi.connectorActivity(20).orEmpty()
            activityPreview = false
        } catch (e: Exception) {
            if (e.isNotDeployedYet()) {
                activity = ConnectorSamples.activity
                activityPreview = true
            }
            // Activity is secondary; a failure here should not hide the connectors.
        }
    }

    LaunchedEffect(reload) {
        loading = true
        error = null
        try {
            connectors = ApiClient.productApi.connectors().orEmpty()
            preview = false
        } catch (e: Exception) {
            if (e.isNotDeployedYet()) {
                if (!preview) connectors = ConnectorSamples.connectors
                preview = true
            } else {
                error = friendlyError(e, str(R.string.connectors_action_load))
            }
        }
        loading = false
        loadActivity()
    }

    // Back from the browser sign-in: ask the server whether each pending one finished.
    LifecycleEventEffect(Lifecycle.Event.ON_RESUME) {
        if (preview) return@LifecycleEventEffect
        val pending = connectors.filter { it.state() == "pending" }
        if (pending.isEmpty()) return@LifecycleEventEffect
        scope.launch {
            for (c in pending) {
                try {
                    replace(ApiClient.productApi.refreshConnector(c.slug))
                } catch (_: Exception) {
                    // Leave it pending; the owner can tap "Check again".
                }
            }
            loadActivity()
        }
    }

    fun connect(c: ConnectorDto) {
        actionError = null
        if (preview) {
            replace(c.copy(connected = true, status = "active", live = false, connected_account = ConnectorSamples.DEMO_ACCOUNT))
            return
        }
        busySlug = c.slug
        scope.launch {
            try {
                val r = ApiClient.productApi.connect(c.slug)
                val url = r.redirect_url
                if (!url.isNullOrBlank()) {
                    replace(c.copy(status = "pending"))
                    if (!openInBrowser(context, url)) actionError = str(R.string.connectors_no_browser)
                } else {
                    // Demo mode or already connected: nothing to sign in to, just reload.
                    replace(
                        try {
                            ApiClient.productApi.refreshConnector(c.slug)
                        } catch (_: Exception) {
                            c.copy(status = r.status ?: "active", connected = (r.status ?: "active") == "active")
                        },
                    )
                }
            } catch (e: Exception) {
                actionError = friendlyError(e, str(R.string.connectors_action_connect, c.name))
            }
            busySlug = null
        }
    }

    fun checkAgain(c: ConnectorDto) {
        actionError = null
        if (preview) return
        busySlug = c.slug
        scope.launch {
            try {
                replace(ApiClient.productApi.refreshConnector(c.slug))
            } catch (e: Exception) {
                actionError = friendlyError(e, str(R.string.connectors_action_check, c.name))
            }
            busySlug = null
        }
    }

    Scaffold(
        topBar = {
            TopAppBar(
                title = { FitText(str(R.string.connectors_title)) },
                navigationIcon = { BackButton(onBack) },
                actions = {
                    IconButton(onClick = { reload++ }) {
                        Icon(Icons.Default.Refresh, contentDescription = str(R.string.connectors_refresh))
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
            if (preview) {
                item {
                    OutlinedCard(modifier = Modifier.fillMaxWidth()) {
                        Text(
                            str(R.string.preview_data_banner),
                            modifier = Modifier.padding(12.dp),
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
            }
            item {
                Text(
                    str(R.string.connectors_intro),
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            actionError?.let { e -> item { Text(e, color = MaterialTheme.colorScheme.error) } }
            when {
                loading && connectors.isEmpty() -> item { LinearProgressIndicator(modifier = Modifier.fillMaxWidth()) }
                error != null && connectors.isEmpty() -> item { ErrorState(error!!, onRetry = { reload++ }) }
                connectors.isEmpty() -> item { Text(str(R.string.connectors_none), style = MaterialTheme.typography.bodyMedium) }
            }

            val ordered = connectors.sortedWith(
                compareBy<ConnectorDto> { PRIORITY_SLUGS.indexOf(it.slug).let { i -> if (i < 0) Int.MAX_VALUE else i } }
                    .thenBy { it.name.lowercase() },
            )
            val groups = ordered.groupBy { it.category?.takeIf { c -> c.isNotBlank() } ?: "other" }
            groups.forEach { (category, list) ->
                item(key = "cat_$category") {
                    Text(categoryLabel(category), style = MaterialTheme.typography.titleMedium, modifier = Modifier.padding(top = 4.dp))
                }
                items(list, key = { it.slug }) { c ->
                    ConnectorCard(
                        c = c,
                        busy = busySlug == c.slug,
                        onConnect = { connect(c) },
                        onCheckAgain = { checkAgain(c) },
                        onDisconnect = { disconnectTarget = c },
                    )
                }
            }

            item(key = "activity_heading") {
                Text(str(R.string.connectors_activity_title), style = MaterialTheme.typography.titleMedium, modifier = Modifier.padding(top = 8.dp))
            }
            if (activityPreview && !preview) {
                item {
                    Text(
                        str(R.string.preview_data_banner),
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
            if (activity.isEmpty()) {
                item { Text(str(R.string.connectors_activity_none), style = MaterialTheme.typography.bodyMedium) }
            } else {
                item(key = "activity_list") {
                    ElevatedCard(modifier = Modifier.fillMaxWidth()) {
                        Column(modifier = Modifier.padding(horizontal = 16.dp, vertical = 8.dp)) {
                            activity.forEachIndexed { i, a ->
                                if (i > 0) HorizontalDivider()
                                ActivityRow(a)
                            }
                        }
                    }
                }
            }
            item { Spacer(Modifier.size(24.dp)) }
        }
    }

    disconnectTarget?.let { target ->
        var busy by remember(target.slug) { mutableStateOf(false) }
        var dialogError by remember(target.slug) { mutableStateOf<String?>(null) }
        AlertDialog(
            onDismissRequest = { if (!busy) disconnectTarget = null },
            title = { Text(str(R.string.connectors_disconnect_title, target.name)) },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(str(R.string.connectors_disconnect_body))
                    dialogError?.let { Text(it, color = MaterialTheme.colorScheme.error) }
                }
            },
            confirmButton = {
                PrimaryButton(
                    enabled = !busy,
                    onClick = {
                        busy = true
                        dialogError = null
                        scope.launch {
                            try {
                                if (!preview) {
                                    val resp = ApiClient.productApi.disconnect(target.slug)
                                    if (!resp.isSuccessful) throw HttpException(resp)
                                }
                                replace(target.copy(connected = false, status = "not_connected", connected_account = null))
                                disconnectTarget = null
                            } catch (e: Exception) {
                                dialogError = friendlyError(e, str(R.string.connectors_action_disconnect, target.name))
                            }
                            busy = false
                        }
                    },
                ) { Text(str(R.string.connectors_disconnect_confirm)) }
            },
            dismissButton = {
                TertiaryButton(onClick = { disconnectTarget = null }, enabled = !busy) { Text(str(R.string.connectors_cancel)) }
            },
        )
    }
}

private fun openInBrowser(context: Context, url: String): Boolean = try {
    context.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)))
    true
} catch (_: ActivityNotFoundException) {
    false
}

private fun categoryLabel(category: String): String = when (category.lowercase()) {
    "calendar", "scheduling" -> str(R.string.connectors_cat_calendar)
    "spreadsheet", "spreadsheets", "sheets", "productivity" -> str(R.string.connectors_cat_sheets)
    "messaging", "communication" -> str(R.string.connectors_cat_messaging)
    "crm", "sales" -> str(R.string.connectors_cat_crm)
    "ecommerce", "e-commerce", "store", "commerce" -> str(R.string.connectors_cat_store)
    "other" -> str(R.string.connectors_cat_other)
    else -> humanize(category)
}

@Composable
private fun ConnectorCard(
    c: ConnectorDto,
    busy: Boolean,
    onConnect: () -> Unit,
    onCheckAgain: () -> Unit,
    onDisconnect: () -> Unit,
) {
    val state = c.state()
    ElevatedCard(modifier = Modifier.fillMaxWidth()) {
        Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                LetterAvatar(c.name)
                Column(modifier = Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                    Text(c.name, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
                    if (state == "active" && !c.connected_account.isNullOrBlank()) {
                        Text(
                            str(R.string.connectors_connected_as, c.connected_account),
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
            }
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                ConnectorStatusLabel(state)
                if (c.live == false && state == "active") {
                    StatusLabel(
                        str(R.string.connectors_demo_mode),
                        container = MaterialTheme.colorScheme.surfaceContainerHighest,
                        content = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
            c.description?.takeIf { it.isNotBlank() }?.let {
                Text(it, style = MaterialTheme.typography.bodyMedium)
            }
            if (c.live == false && state == "active") {
                Text(
                    str(R.string.connectors_demo_help),
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            val actions = c.actions.orEmpty()
            if (actions.isNotEmpty()) {
                Text(str(R.string.connectors_lets_agent), style = MaterialTheme.typography.labelLarge)
                ActionGroup(str(R.string.connectors_during_call), actions.filter { it.phase != "after_call" })
                ActionGroup(str(R.string.connectors_after_call), actions.filter { it.phase == "after_call" })
            }
            when (state) {
                "pending" -> Text(
                    str(R.string.connectors_pending_help),
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                "expired" -> Text(
                    str(R.string.connectors_expired_help),
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.error,
                )
                "failed" -> Text(
                    str(R.string.connectors_failed_help),
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.error,
                )
            }
            if (busy) LinearProgressIndicator(modifier = Modifier.fillMaxWidth())
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                when (state) {
                    "active" -> SecondaryButton(onClick = onDisconnect, enabled = !busy) {
                        Text(str(R.string.connectors_disconnect))
                    }
                    "pending" -> {
                        PrimaryButton(onClick = onCheckAgain, enabled = !busy) { Text(str(R.string.connectors_check_again)) }
                        TertiaryButton(onClick = onConnect, enabled = !busy) { Text(str(R.string.connectors_open_again)) }
                    }
                    "expired" -> PrimaryButton(onClick = onConnect, enabled = !busy) { Text(str(R.string.connectors_reconnect)) }
                    "failed" -> PrimaryButton(onClick = onConnect, enabled = !busy) { Text(str(R.string.connectors_try_again)) }
                    else -> PrimaryButton(onClick = onConnect, enabled = !busy) { Text(str(R.string.connectors_connect)) }
                }
            }
        }
    }
}

@Composable
private fun ActionGroup(heading: String, actions: List<ConnectorActionDto>) {
    if (actions.isEmpty()) return
    Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
        Text(heading, style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
        actions.forEach { a ->
            Text(str(R.string.connectors_action_bullet, a.title), style = MaterialTheme.typography.bodyMedium)
        }
    }
}

@Composable
private fun ConnectorStatusLabel(state: String) {
    when (state) {
        "active" -> StatusLabel(str(R.string.connectors_status_active))
        "pending" -> StatusLabel(
            str(R.string.connectors_status_pending),
            container = MaterialTheme.colorScheme.surfaceContainerHighest,
            content = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        "expired" -> StatusLabel(
            str(R.string.connectors_status_expired),
            container = MaterialTheme.colorScheme.errorContainer,
            content = MaterialTheme.colorScheme.onErrorContainer,
        )
        "failed" -> StatusLabel(
            str(R.string.connectors_status_failed),
            container = MaterialTheme.colorScheme.errorContainer,
            content = MaterialTheme.colorScheme.onErrorContainer,
        )
        else -> StatusLabel(
            str(R.string.connectors_status_not_connected),
            container = MaterialTheme.colorScheme.surfaceContainerHigh,
            content = MaterialTheme.colorScheme.onSurfaceVariant,
        )
    }
}

/** The app has no image loader, so a logo is the name's first letter in a circle. */
@Composable
private fun LetterAvatar(name: String) {
    Box(
        modifier = Modifier
            .sizeIn(minWidth = 40.dp, minHeight = 40.dp)
            .background(MaterialTheme.colorScheme.surfaceContainerHighest, CircleShape),
        contentAlignment = Alignment.Center,
    ) {
        Text(
            name.trim().take(1).uppercase(),
            style = MaterialTheme.typography.titleMedium,
            fontWeight = FontWeight.Bold,
            modifier = Modifier.padding(8.dp),
        )
    }
}

@Composable
private fun ActivityRow(a: ConnectorActivityDto) {
    Column(modifier = Modifier.fillMaxWidth().padding(vertical = 10.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
        Text(
            a.summary?.takeIf { it.isNotBlank() } ?: a.action?.let(::humanize) ?: str(R.string.connectors_activity_unknown),
            style = MaterialTheme.typography.bodyMedium,
        )
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
            when (a.status?.lowercase()) {
                "success", "succeeded", "done", "ok", "completed" -> StatusLabel(str(R.string.connectors_activity_done))
                "failed", "error" -> StatusLabel(
                    str(R.string.connectors_activity_failed),
                    container = MaterialTheme.colorScheme.errorContainer,
                    content = MaterialTheme.colorScheme.onErrorContainer,
                )
                null, "" -> {}
                else -> StatusLabel(
                    humanize(a.status.orEmpty()),
                    container = MaterialTheme.colorScheme.surfaceContainerHighest,
                    content = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            val time = ServerTime.label(a.at)
            if (time.isNotBlank()) {
                Text(time, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }
    }
}

/** Shown while the connector routes are not deployed. */
private object ConnectorSamples {
    const val DEMO_ACCOUNT = "owner@yourshop.in"

    val connectors = listOf(
        ConnectorDto(
            slug = "googlecalendar", name = "Google Calendar", category = "calendar",
            description = "Book appointments into your calendar while the customer is on the call.",
            logo_url = null, connected = true, connected_account = "owner@yourshop.in", status = "active", live = false,
            actions = listOf(
                ConnectorActionDto("calendar.check_free_slots", "Check free time slots", "live"),
                ConnectorActionDto("calendar.create_event", "Book an appointment", "live"),
            ),
        ),
        ConnectorDto(
            slug = "googlesheets", name = "Google Sheets", category = "spreadsheet",
            description = "Write each call's name, number and order into a sheet.",
            logo_url = null, connected = true, connected_account = "owner@yourshop.in", status = "active", live = false,
            actions = listOf(ConnectorActionDto("sheets.append_row", "Add a row for every call", "after_call")),
        ),
        ConnectorDto(
            slug = "whatsapp", name = "WhatsApp Business", category = "messaging",
            description = "Send the customer a confirmation message after the call.",
            logo_url = null, connected = false, connected_account = null, status = "not_connected", live = false,
            actions = listOf(ConnectorActionDto("whatsapp.send_message", "Send a WhatsApp message", "after_call")),
        ),
        ConnectorDto(
            slug = "zoho", name = "Zoho CRM", category = "crm",
            description = "Save new leads and call notes in Zoho.",
            logo_url = null, connected = false, connected_account = null, status = "not_connected", live = false,
            actions = listOf(
                ConnectorActionDto("zoho.find_contact", "Look up the caller", "live"),
                ConnectorActionDto("zoho.create_lead", "Save a new lead", "after_call"),
            ),
        ),
        ConnectorDto(
            slug = "hubspot", name = "HubSpot", category = "crm",
            description = "Add contacts and log calls in HubSpot.",
            logo_url = null, connected = false, connected_account = null, status = "not_connected", live = false,
            actions = listOf(
                ConnectorActionDto("hubspot.find_contact", "Look up the caller", "live"),
                ConnectorActionDto("hubspot.log_call", "Log the call with a summary", "after_call"),
            ),
        ),
        ConnectorDto(
            slug = "shopify", name = "Shopify", category = "ecommerce",
            description = "Tell callers where their order is.",
            logo_url = null, connected = false, connected_account = null, status = "not_connected", live = false,
            actions = listOf(ConnectorActionDto("shopify.order_status", "Check an order's status", "live")),
        ),
    )

    val activity = listOf(
        ConnectorActivityDto("act_1", "calendar.create_event", "success", "call_101", "2026-12-26T05:42:00Z", "Booked Ramesh Kumar for 27 Dec, 11:00 am"),
        ConnectorActivityDto("act_2", "sheets.append_row", "success", "call_101", "2026-12-26T05:43:00Z", "Added Ramesh Kumar, +91 98765 43210 to Orders sheet"),
        ConnectorActivityDto("act_3", "sheets.append_row", "success", "call_098", "2026-12-25T12:10:00Z", "Added Sunita Devi, +91 91234 56789 to Orders sheet"),
        ConnectorActivityDto("act_4", "calendar.create_event", "failed", "call_095", "2026-12-25T09:05:00Z", "Could not book: that time was already taken"),
    )
}
