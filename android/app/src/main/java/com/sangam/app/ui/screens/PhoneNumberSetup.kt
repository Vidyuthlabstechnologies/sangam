package com.sangam.app.ui.screens

import android.content.Intent
import android.net.Uri
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.unit.dp
import com.sangam.app.R
import com.sangam.app.network.ApiClient
import com.sangam.app.ui.components.PrimaryButton
import com.sangam.app.ui.components.SecondaryButton
import com.sangam.app.ui.components.friendlyError
import com.sangam.app.ui.components.str
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

/** The kinds of business Vobiz verifies, in the order offered. */
private val BUSINESS_TYPES = listOf(
    "individual" to R.string.business_individual,
    "proprietorship" to R.string.business_proprietorship,
    "private_limited" to R.string.business_private_limited,
    "llp" to R.string.business_llp,
    "partnership" to R.string.business_partnership,
    "public_limited" to R.string.business_public_limited,
    "trust" to R.string.business_trust,
    "society" to R.string.business_society,
    "huf" to R.string.business_huf,
    "government" to R.string.business_government,
)

private const val POLL_MS = 20_000L

/**
 * The identity check a business passes before it gets its own number. Vobiz runs
 * the check on its own page; this shows where it has got to.
 */
@Composable
fun PhoneNumberSetup(refreshKey: Any?, onNumber: (String) -> Unit) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var status by remember { mutableStateOf<String?>(null) }
    var failed by remember { mutableStateOf("") }
    var businessType by remember { mutableStateOf<String?>(null) }
    var email by remember { mutableStateOf("") }
    var menuOpen by remember { mutableStateOf(false) }
    var busy by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }

    fun show(body: Map<String, Any>) {
        status = body["status"] as? String
        failed = (body["failed_documents"] as? List<*>).orEmpty().joinToString(", ")
        if (businessType == null) {
            businessType = (body["business_type"] ?: body["suggested_business_type"]) as? String
        }
        (body["number"] as? String)?.takeIf { it.isNotBlank() && status == "ready" }?.let(onNumber)
    }

    suspend fun load() {
        try {
            show(ApiClient.onboardingApi.phoneStatus())
        } catch (_: Exception) {
            // Shown again on the next poll or visit.
        }
    }

    fun openCheck(retry: Boolean) {
        scope.launch {
            busy = true
            error = null
            try {
                val body = if (retry) {
                    ApiClient.onboardingApi.retryPhoneCheck()
                } else {
                    val form = mutableMapOf<String, String>()
                    businessType?.let { form["business_type"] = it }
                    if (email.isNotBlank()) form["email"] = email.trim()
                    ApiClient.onboardingApi.startPhoneCheck(form)
                }
                show(body)
                (body["verification_url"] as? String)?.takeIf { it.startsWith("https://kyc.vobiz.ai/") }?.let {
                    context.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(it)))
                }
            } catch (e: Exception) {
                error = friendlyError(e, str(R.string.verify_your_business))
            } finally {
                busy = false
            }
        }
    }

    // Keeps looking while Vobiz checks the documents or the number is being set up.
    LaunchedEffect(refreshKey, status) {
        load()
        while (status == "identity_check_pending" || status == "setting_up") {
            delay(POLL_MS)
            load()
        }
    }

    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        when (status) {
            "not_started" -> {
                Text(stringResource(R.string.verify_business_hint), style = MaterialTheme.typography.bodySmall)
                Box {
                    SecondaryButton(onClick = { menuOpen = true }, modifier = Modifier.fillMaxWidth()) {
                        val label: Int? = BUSINESS_TYPES.firstOrNull { it.first == businessType }?.second
                        Text(stringResource(label ?: R.string.what_kind_of_business))
                    }
                    DropdownMenu(expanded = menuOpen, onDismissRequest = { menuOpen = false }) {
                        BUSINESS_TYPES.forEach { (id, label) ->
                            DropdownMenuItem(
                                text = { Text(stringResource(label)) },
                                onClick = {
                                    businessType = id
                                    menuOpen = false
                                },
                            )
                        }
                    }
                }
                OutlinedTextField(
                    value = email,
                    onValueChange = { email = it },
                    label = { Text(stringResource(R.string.email_for_the_check)) },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
                PrimaryButton(
                    onClick = { openCheck(retry = false) },
                    enabled = !busy && businessType != null,
                    modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp),
                ) { Text(stringResource(R.string.verify_your_business)) }
            }
            "identity_check_pending", "identity_check_failed" -> {
                Text(
                    when {
                        status == "identity_check_pending" -> stringResource(R.string.documents_being_checked)
                        failed.isBlank() -> stringResource(R.string.identity_check_failed)
                        else -> stringResource(R.string.identity_check_failed_for, failed)
                    }
                )
                SecondaryButton(
                    onClick = { openCheck(retry = true) },
                    enabled = !busy,
                    modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp),
                ) { Text(stringResource(R.string.open_the_check_again)) }
            }
            "payment_needed" -> Text(stringResource(R.string.verified_choose_a_plan))
            "setting_up" -> Text(stringResource(R.string.number_being_set_up))
        }
        error?.let { Text(it, color = MaterialTheme.colorScheme.error) }
    }
}
