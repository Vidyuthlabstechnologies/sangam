package com.sangam.app.ui.screens

import com.sangam.app.BuildConfig
import com.sangam.app.R
import com.sangam.app.ui.components.BackButton
import com.sangam.app.ui.components.ErrorState
import com.sangam.app.ui.components.FitText
import com.sangam.app.ui.components.PrimaryButton
import com.sangam.app.ui.components.SecondaryButton
import com.sangam.app.ui.components.StatusLabel
import com.sangam.app.ui.components.TertiaryButton
import com.sangam.app.ui.components.friendlyError
import com.sangam.app.ui.components.humanize
import com.sangam.app.ui.components.indianGrouping
import com.sangam.app.ui.components.rupeesFromPaise
import com.sangam.app.ui.components.str

import android.content.ActivityNotFoundException
import android.content.Context
import android.content.Intent
import android.net.Uri
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.OpenInNew
import androidx.compose.material.icons.automirrored.filled.ReceiptLong
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.ErrorOutline
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.ElevatedCard
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedCard
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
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
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LifecycleEventEffect
import com.sangam.app.network.ApiClient
import com.sangam.app.network.CheckoutRequest
import com.sangam.app.network.InvoiceDto
import com.sangam.app.network.PlanDto
import com.sangam.app.network.SubscriptionDto
import com.sangam.app.network.isNotDeployedYet
import com.sangam.app.network.normalized
import com.sangam.app.network.plans
import com.sangam.app.network.absoluteApiUrl
import kotlinx.coroutines.launch
import java.time.LocalDate
import java.time.LocalDateTime
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.ZoneOffset
import java.time.format.DateTimeFormatter
import java.util.Locale

/*
 * Subscription management. The APK has no payment SDK: choosing a plan asks the server
 * for a hosted checkout page and opens it in the browser. When the person comes back to
 * the app the screen reloads the subscription, so the new plan shows once the payment
 * webhook has reached the server. Prices from the server exclude GST.
 */

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SubscriptionScreen(onBack: () -> Unit) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val snackbar = remember { SnackbarHostState() }

    var subscription by remember { mutableStateOf<SubscriptionDto?>(null) }
    var plans by remember { mutableStateOf<List<PlanDto>>(emptyList()) }
    var invoices by remember { mutableStateOf<List<InvoiceDto>>(emptyList()) }
    var loading by remember { mutableStateOf(true) }
    var loadedOnce by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    var preview by remember { mutableStateOf(false) }
    var busyPlanId by remember { mutableStateOf<String?>(null) }
    var cancelling by remember { mutableStateOf(false) }
    var confirmCancel by remember { mutableStateOf(false) }
    var showPreviewPayDialog by remember { mutableStateOf(false) }
    var sentToCheckout by remember { mutableStateOf(false) }

    fun usePreview() {
        preview = true
        subscription = BillingSample.subscription()
        plans = BillingSample.plans
        invoices = BillingSample.invoices()
        error = null
    }

    suspend fun loadAll() {
        loading = true
        error = null
        try {
            val api = ApiClient.productApi
            val sub = api.subscription().normalized()
            val p = api.plans()
            // Invoices are secondary: a failure there should not hide the plan.
            val inv = try {
                api.invoices()
            } catch (_: Exception) {
                emptyList()
            }
            subscription = sub
            plans = p.orEmpty()
            invoices = inv.orEmpty()
            preview = false
            sentToCheckout = false
        } catch (e: Exception) {
            if (e.isNotDeployedYet()) usePreview() else error = friendlyError(e, str(R.string.billing_load_action))
        }
        loading = false
        loadedOnce = true
    }

    /** Quiet reload after the browser: no spinner, keep what is on screen if it fails. */
    suspend fun reloadSubscription() {
        if (preview) return
        try {
            subscription = ApiClient.productApi.subscription().normalized()
            invoices = try {
                ApiClient.productApi.invoices().orEmpty()
            } catch (_: Exception) {
                invoices
            }
        } catch (_: Exception) {
            // Leave the current card; the refresh button is there.
        }
    }

    LaunchedEffect(Unit) { loadAll() }

    // The first ON_RESUME comes with the first frame, which LaunchedEffect already covers.
    LifecycleEventEffect(Lifecycle.Event.ON_RESUME) {
        if (loadedOnce) {
            scope.launch { reloadSubscription() }
        }
    }

    fun choosePlan(plan: PlanDto) {
        if (preview) {
            showPreviewPayDialog = true
            return
        }
        busyPlanId = plan.id
        scope.launch {
            try {
                val url = ApiClient.productApi.checkout(CheckoutRequest(plan.id)).checkout_url
                if (url.isNullOrBlank()) {
                    // A downgrade needs no payment; it starts at the end of the period.
                    reloadSubscription()
                    snackbar.showSnackbar(str(R.string.billing_change_at_period_end))
                } else if (openUrl(context, url)) {
                    sentToCheckout = true
                } else {
                    snackbar.showSnackbar(str(R.string.billing_no_browser))
                }
            } catch (e: Exception) {
                if (e.isNotDeployedYet()) {
                    showPreviewPayDialog = true
                } else if (e is retrofit2.HttpException && e.code() == 503) {
                    snackbar.showSnackbar(str(R.string.billing_payments_not_set_up))
                } else {
                    snackbar.showSnackbar(friendlyError(e, str(R.string.billing_checkout_action)))
                }
            }
            busyPlanId = null
        }
    }

    fun payOpenBill() {
        if (preview) {
            showPreviewPayDialog = true
            return
        }
        busyPlanId = subscription?.plan_id ?: "pay"
        scope.launch {
            try {
                val url = ApiClient.productApi.payOpenBill().checkout_url
                if (url.isNullOrBlank()) {
                    snackbar.showSnackbar(str(R.string.billing_no_checkout_url))
                } else if (openUrl(context, url)) {
                    sentToCheckout = true
                } else {
                    snackbar.showSnackbar(str(R.string.billing_no_browser))
                }
            } catch (e: Exception) {
                if (e is retrofit2.HttpException && e.code() == 503) {
                    snackbar.showSnackbar(str(R.string.billing_payments_not_set_up))
                } else {
                    snackbar.showSnackbar(friendlyError(e, str(R.string.billing_checkout_action)))
                }
            }
            busyPlanId = null
        }
    }

    fun resumePlan() {
        if (preview) {
            subscription = subscription?.copy(status = "active")
            return
        }
        scope.launch {
            try {
                subscription = ApiClient.productApi.resumeSubscription().normalized()
                snackbar.showSnackbar(str(R.string.billing_resumed_done))
            } catch (e: Exception) {
                snackbar.showSnackbar(friendlyError(e, str(R.string.billing_resume_action)))
            }
        }
    }

    fun cancelNow() {
        confirmCancel = false
        if (preview) {
            subscription = subscription?.copy(status = "canceled")
            scope.launch { snackbar.showSnackbar(str(R.string.billing_cancelled_done)) }
            return
        }
        cancelling = true
        scope.launch {
            try {
                subscription = ApiClient.productApi.cancelSubscription().normalized()
                snackbar.showSnackbar(str(R.string.billing_cancelled_done))
            } catch (e: Exception) {
                if (e.isNotDeployedYet()) {
                    subscription = subscription?.copy(status = "canceled")
                    snackbar.showSnackbar(str(R.string.billing_cancelled_done))
                } else {
                    snackbar.showSnackbar(friendlyError(e, str(R.string.billing_cancel_action)))
                }
            }
            cancelling = false
        }
    }

    val sub = subscription
    val webUrl: String? = sub?.manage_url?.takeIf { it.isNotBlank() }
        ?: BuildConfig.WEB_APP_URL.trim().takeIf { it.isNotBlank() }?.let { it.trimEnd('/') + "/billing" }

    Scaffold(
        topBar = {
            TopAppBar(
                title = { FitText(str(R.string.billing_title)) },
                navigationIcon = { BackButton(onBack) },
                actions = {
                    IconButton(onClick = { scope.launch { loadAll() } }, enabled = !loading) {
                        Icon(Icons.Default.Refresh, contentDescription = str(R.string.billing_refresh))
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
            if (loading && sub == null) {
                item { LinearProgressIndicator(modifier = Modifier.fillMaxWidth()) }
            }
            val err = error
            if (err != null && sub == null) {
                item { ErrorState(err, onRetry = { scope.launch { loadAll() } }) }
                return@LazyColumn
            }
            if (preview) {
                item { PreviewBanner() }
            }
            if (sub != null) {
                item {
                    CurrentPlanCard(
                        sub = sub,
                        busy = busyPlanId != null,
                        onUpdatePayment = { payOpenBill() },
                        onResume = { resumePlan() },
                    )
                }
            }
            if (sentToCheckout) {
                item {
                    Text(
                        str(R.string.billing_after_payment),
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }

            if (!loading || plans.isNotEmpty()) {
                item {
                    Column(verticalArrangement = Arrangement.spacedBy(4.dp), modifier = Modifier.padding(top = 8.dp)) {
                        Text(str(R.string.billing_plans), style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
                        Text(
                            str(R.string.billing_plans_hint),
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
                if (plans.isEmpty() && !loading) {
                    item {
                        Text(
                            str(R.string.billing_no_plans),
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
                items(plans, key = { it.id }) { plan ->
                    PlanCard(
                        plan = plan,
                        sub = sub,
                        busy = busyPlanId == plan.id,
                        enabled = busyPlanId == null,
                        onChoose = { choosePlan(plan) },
                    )
                }

                item {
                    Text(
                        str(R.string.billing_invoices),
                        style = MaterialTheme.typography.titleMedium,
                        fontWeight = FontWeight.Bold,
                        modifier = Modifier.padding(top = 8.dp),
                    )
                }
                if (invoices.isEmpty()) {
                    item {
                        Text(
                            str(R.string.billing_no_invoices),
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
                items(invoices, key = { it.id }) { inv ->
                    InvoiceRow(inv, onOpen = { url ->
                        if (!openUrl(context, url)) scope.launch { snackbar.showSnackbar(str(R.string.billing_no_browser)) }
                    })
                }

                if (webUrl != null) {
                    item {
                        TertiaryButton(onClick = {
                            if (!openUrl(context, webUrl)) scope.launch { snackbar.showSnackbar(str(R.string.billing_no_browser)) }
                        }) {
                            Icon(Icons.AutoMirrored.Filled.OpenInNew, contentDescription = null, modifier = Modifier.size(18.dp))
                            Spacer(Modifier.width(8.dp))
                            Text(str(R.string.billing_manage_on_web))
                        }
                    }
                }
                if (sub != null && sub.status in setOf("trial", "active", "past_due", "pending_payment")) {
                    item {
                        TertiaryButton(
                            onClick = { confirmCancel = true },
                            enabled = !cancelling,
                            colors = androidx.compose.material3.ButtonDefaults.textButtonColors(
                                contentColor = MaterialTheme.colorScheme.error,
                            ),
                        ) {
                            Text(str(R.string.billing_cancel_subscription))
                        }
                    }
                }
            }
        }
    }

    if (confirmCancel && sub != null) {
        val until = formatPlanDate(sub.renews_at ?: sub.trial_ends_at)
        AlertDialog(
            onDismissRequest = { confirmCancel = false },
            title = { Text(str(R.string.billing_cancel_title)) },
            text = {
                Text(
                    if (until != null) str(R.string.billing_cancel_body_date, until) else str(R.string.billing_cancel_body),
                )
            },
            confirmButton = {
                TertiaryButton(
                    onClick = { cancelNow() },
                    colors = androidx.compose.material3.ButtonDefaults.textButtonColors(
                        contentColor = MaterialTheme.colorScheme.error,
                    ),
                ) { Text(str(R.string.billing_cancel_subscription)) }
            },
            dismissButton = {
                TertiaryButton(onClick = { confirmCancel = false }) { Text(str(R.string.billing_keep_plan)) }
            },
        )
    }

    if (showPreviewPayDialog) {
        AlertDialog(
            onDismissRequest = { showPreviewPayDialog = false },
            title = { Text(str(R.string.billing_preview_payments_title)) },
            text = { Text(str(R.string.billing_preview_payments_body)) },
            confirmButton = {
                TertiaryButton(onClick = { showPreviewPayDialog = false }) { Text(str(R.string.billing_ok)) }
            },
        )
    }
}

@Composable
private fun PreviewBanner() {
    Surface(
        color = MaterialTheme.colorScheme.secondaryContainer,
        contentColor = MaterialTheme.colorScheme.onSecondaryContainer,
        shape = MaterialTheme.shapes.medium,
        modifier = Modifier.fillMaxWidth(),
    ) {
        Text(
            str(R.string.preview_data_banner),
            style = MaterialTheme.typography.bodyMedium,
            modifier = Modifier.padding(12.dp),
        )
    }
}

@Composable
private fun CurrentPlanCard(sub: SubscriptionDto, busy: Boolean, onUpdatePayment: () -> Unit, onResume: () -> Unit) {
    val errorColor = MaterialTheme.colorScheme.error
    ElevatedCard(modifier = Modifier.fillMaxWidth()) {
        Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            Text(
                str(R.string.billing_current_plan),
                style = MaterialTheme.typography.labelLarge,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                val name = sub.plan_name?.takeIf { it.isNotBlank() }
                Text(
                    if (name != null && sub.status != "none") str(R.string.billing_plan_name, name) else str(R.string.billing_no_plan_name),
                    style = MaterialTheme.typography.titleLarge,
                    fontWeight = FontWeight.Bold,
                    modifier = Modifier.weight(1f),
                )
                SubscriptionStatusLabel(sub.status)
            }

            val dateLine = when (sub.status) {
                "trial" -> formatPlanDate(sub.trial_ends_at)?.let { str(R.string.billing_trial_ends_on, it) }
                "active" -> formatPlanDate(sub.renews_at)?.let { str(R.string.billing_renews_on, it) }
                "canceled" -> formatPlanDate(sub.renews_at ?: sub.trial_ends_at)?.let { str(R.string.billing_ends_on, it) }
                    ?: str(R.string.billing_cancelled_no_date)
                "none" -> str(R.string.billing_none_hint)
                else -> null
            }
            if (dateLine != null) {
                Text(dateLine, style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }

            if (sub.status != "none") {
                val used = (sub.minutes_used ?: 0).coerceAtLeast(0)
                val included = sub.minutes_included?.takeIf { it > 0 }
                val usageText = if (included != null) {
                    str(R.string.billing_minutes_used, indianGrouping(used.toLong()), indianGrouping(included.toLong()))
                } else {
                    str(R.string.billing_minutes_used_no_limit, indianGrouping(used.toLong()))
                }
                if (included != null) {
                    val a11y = str(R.string.billing_minutes_used_a11y)
                    LinearProgressIndicator(
                        progress = { (used.toFloat() / included).coerceIn(0f, 1f) },
                        modifier = Modifier
                            .fillMaxWidth()
                            .semantics { contentDescription = "$a11y: $usageText" },
                        color = if (used >= included) errorColor else MaterialTheme.colorScheme.primary,
                    )
                }
                Text(usageText, style = MaterialTheme.typography.bodyMedium)
            }

            if (sub.status == "canceled" && sub.renews_at != null) {
                SecondaryButton(onClick = onResume, enabled = !busy, modifier = Modifier.fillMaxWidth()) {
                    Text(str(R.string.billing_resume))
                }
            }
            if (sub.status == "pending_payment" || sub.status == "past_due") {
                Surface(
                    color = MaterialTheme.colorScheme.errorContainer,
                    contentColor = MaterialTheme.colorScheme.onErrorContainer,
                    shape = MaterialTheme.shapes.medium,
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Column(modifier = Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            Icon(Icons.Default.ErrorOutline, contentDescription = null)
                            Text(
                                if (sub.status == "pending_payment") str(R.string.billing_pending_payment_message) else str(R.string.billing_past_due_message),
                                style = MaterialTheme.typography.bodyMedium,
                            )
                        }
                        PrimaryButton(onClick = onUpdatePayment, enabled = !busy, modifier = Modifier.fillMaxWidth()) {
                            Text(if (sub.status == "pending_payment") str(R.string.billing_pay_now) else str(R.string.billing_update_payment))
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun SubscriptionStatusLabel(status: String) {
    val text = when (status) {
        "trial" -> str(R.string.billing_status_trial)
        "active" -> str(R.string.billing_status_active)
        "past_due" -> str(R.string.billing_status_past_due)
        "pending_payment" -> str(R.string.billing_status_pending_payment)
        "canceled" -> str(R.string.billing_status_cancelled)
        "none" -> str(R.string.billing_status_none)
        else -> humanize(status)
    }
    when (status) {
        "past_due", "pending_payment" -> StatusLabel(
            text,
            container = MaterialTheme.colorScheme.errorContainer,
            content = MaterialTheme.colorScheme.onErrorContainer,
        )
        "active" -> StatusLabel(
            text,
            container = MaterialTheme.colorScheme.primary,
            content = MaterialTheme.colorScheme.onPrimary,
        )
        else -> StatusLabel(text)
    }
}

@Composable
private fun PlanCard(plan: PlanDto, sub: SubscriptionDto?, busy: Boolean, enabled: Boolean, onChoose: () -> Unit) {
    val isCurrent = sub != null && sub.plan_id == plan.id && sub.status in setOf("trial", "active", "past_due", "pending_payment")
    val content: @Composable () -> Unit = {
        Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(
                    plan.name,
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.Bold,
                    modifier = Modifier.weight(1f),
                )
                if (plan.recommended) StatusLabel(str(R.string.billing_recommended))
            }
            Column {
                Text(
                    str(R.string.billing_price_month, rupeesFromPaise(plan.price_paise_month)),
                    style = MaterialTheme.typography.headlineSmall,
                    fontWeight = FontWeight.Bold,
                )
                Text(
                    str(R.string.billing_plus_gst),
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            plan.minutes_included?.let {
                PlanLine(str(R.string.billing_minutes_included, indianGrouping(it.toLong())))
            }
            plan.agents_included?.let {
                PlanLine(
                    if (it == 1) str(R.string.billing_agents_included_one)
                    else str(R.string.billing_agents_included, indianGrouping(it.toLong())),
                )
            }
            plan.features.orEmpty().forEach { PlanLine(it) }

            val chooseA11y = str(R.string.billing_choose_plan_a11y, plan.name)
            when {
                isCurrent && sub?.status == "active" -> SecondaryButton(
                    onClick = {},
                    enabled = false,
                    modifier = Modifier.fillMaxWidth(),
                ) { Text(str(R.string.billing_current_plan_button)) }
                isCurrent -> PrimaryButton(
                    onClick = onChoose,
                    enabled = enabled,
                    modifier = Modifier.fillMaxWidth().semantics { contentDescription = chooseA11y },
                ) { Text(if (busy) str(R.string.billing_opening) else str(R.string.billing_pay_for_plan)) }
                plan.recommended -> PrimaryButton(
                    onClick = onChoose,
                    enabled = enabled,
                    modifier = Modifier.fillMaxWidth().semantics { contentDescription = chooseA11y },
                ) { Text(if (busy) str(R.string.billing_opening) else str(R.string.billing_choose)) }
                else -> SecondaryButton(
                    onClick = onChoose,
                    enabled = enabled,
                    modifier = Modifier.fillMaxWidth().semantics { contentDescription = chooseA11y },
                ) { Text(if (busy) str(R.string.billing_opening) else str(R.string.billing_choose)) }
            }
        }
    }
    if (plan.recommended || isCurrent) {
        ElevatedCard(modifier = Modifier.fillMaxWidth()) { content() }
    } else {
        OutlinedCard(modifier = Modifier.fillMaxWidth()) { content() }
    }
}

@Composable
private fun PlanLine(text: String) {
    Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.Top) {
        Icon(
            Icons.Default.Check,
            contentDescription = null,
            modifier = Modifier.size(18.dp).padding(top = 2.dp),
            tint = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        Text(text, style = MaterialTheme.typography.bodyMedium, modifier = Modifier.weight(1f))
    }
}

@Composable
private fun InvoiceRow(inv: InvoiceDto, onOpen: (String) -> Unit) {
    val date = formatInvoiceDate(inv.date) ?: inv.date.orEmpty()
    val url = inv.url?.takeIf { it.isNotBlank() }
    val rowContent: @Composable () -> Unit = {
        Row(
            modifier = Modifier.padding(16.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Icon(Icons.AutoMirrored.Filled.ReceiptLong, contentDescription = null, tint = MaterialTheme.colorScheme.onSurfaceVariant)
            Column(modifier = Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                Text(str(R.string.billing_invoice_amount, rupeesFromPaise(inv.amount_paise)), style = MaterialTheme.typography.bodyLarge, fontWeight = FontWeight.Bold)
                if (date.isNotBlank()) {
                    Text(date, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
            }
            inv.status?.takeIf { it.isNotBlank() }?.let { InvoiceStatusLabel(it) }
            if (url != null) {
                Icon(Icons.AutoMirrored.Filled.OpenInNew, contentDescription = null, tint = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }
    }
    if (url != null) {
        val a11y = str(R.string.billing_invoice_open_a11y, date)
        OutlinedCard(
            onClick = { onOpen(absoluteApiUrl(url)) },
            modifier = Modifier.fillMaxWidth().semantics { contentDescription = a11y },
        ) { rowContent() }
    } else {
        OutlinedCard(modifier = Modifier.fillMaxWidth()) { rowContent() }
    }
}

@Composable
private fun InvoiceStatusLabel(status: String) {
    when (status.lowercase()) {
        "paid" -> StatusLabel(str(R.string.billing_invoice_paid))
        "due", "open", "pending", "issued" -> StatusLabel(str(R.string.billing_invoice_due))
        "failed", "past_due", "unpaid" -> StatusLabel(
            str(R.string.billing_invoice_failed),
            container = MaterialTheme.colorScheme.errorContainer,
            content = MaterialTheme.colorScheme.onErrorContainer,
        )
        "refunded" -> StatusLabel(str(R.string.billing_invoice_refunded))
        "void" -> StatusLabel(str(R.string.billing_invoice_void))
        else -> StatusLabel(humanize(status))
    }
}

/** Opens a link in the browser. False when the phone has nothing that can open it. */
private fun openUrl(context: Context, url: String): Boolean = try {
    context.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
    true
} catch (_: ActivityNotFoundException) {
    false
} catch (_: SecurityException) {
    false
}

/**
 * Server dates arrive as a plain date ("2027-01-09"), an offset time, or a UTC time with no
 * offset. Read them as the local calendar day the person will see.
 */
private fun parseServerDate(raw: String?): LocalDate? {
    if (raw.isNullOrBlank()) return null
    val zone = ZoneId.systemDefault()
    return try {
        OffsetDateTime.parse(raw).atZoneSameInstant(zone).toLocalDate()
    } catch (_: Exception) {
        try {
            LocalDateTime.parse(raw).atOffset(ZoneOffset.UTC).atZoneSameInstant(zone).toLocalDate()
        } catch (_: Exception) {
            try {
                LocalDate.parse(raw.take(10))
            } catch (_: Exception) {
                null
            }
        }
    }
}

/** "9 Jan" this year, "9 Jan 2028" otherwise. */
private fun formatPlanDate(raw: String?): String? {
    val d = parseServerDate(raw) ?: return null
    val pattern = if (d.year == LocalDate.now().year) "d MMM" else "d MMM yyyy"
    return DateTimeFormatter.ofPattern(pattern, Locale.getDefault()).format(d)
}

/** Invoices always show the year: "12 Nov 2026". */
private fun formatInvoiceDate(raw: String?): String? {
    val d = parseServerDate(raw) ?: return null
    return DateTimeFormatter.ofPattern("d MMM yyyy", Locale.getDefault()).format(d)
}

/** Sample data while the billing routes are not deployed. Never sent to the server. */
private object BillingSample {
    val plans = listOf(
        PlanDto(
            id = "starter",
            name = "Starter",
            price_paise_month = 99_900,
            minutes_included = 200,
            agents_included = 1,
            features = listOf("Incoming calls on your own number", "Call recordings and summaries", "Hindi and English"),
            recommended = false,
        ),
        PlanDto(
            id = "growth",
            name = "Growth",
            price_paise_month = 299_900,
            minutes_included = 800,
            agents_included = 3,
            features = listOf(
                "Everything in Starter",
                "Outgoing call lists",
                "Connect Google Sheets, Calendar and WhatsApp",
                "11 Indian languages",
            ),
            recommended = true,
        ),
        PlanDto(
            id = "business",
            name = "Business",
            price_paise_month = 799_900,
            minutes_included = 2_500,
            agents_included = 10,
            features = listOf("Everything in Growth", "Your own cloned voice", "Priority support on phone"),
            recommended = false,
        ),
    )

    fun subscription() = SubscriptionDto(
        plan_id = "growth",
        plan_name = "Growth",
        status = "trial",
        renews_at = null,
        trial_ends_at = LocalDate.now().plusDays(14).toString(),
        minutes_used = 46,
        minutes_included = 100,
        manage_url = null,
    )

    fun invoices(): List<InvoiceDto> {
        val today = LocalDate.now()
        return listOf(
            InvoiceDto(id = "sample-inv-2", date = today.minusDays(20).toString(), amount_paise = 117_882, status = "paid", url = null),
            InvoiceDto(id = "sample-inv-1", date = today.minusDays(51).toString(), amount_paise = 117_882, status = "paid", url = null),
        )
    }
}
