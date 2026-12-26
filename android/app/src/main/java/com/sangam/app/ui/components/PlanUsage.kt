package com.sangam.app.ui.components

import com.sangam.app.R

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.KeyboardArrowRight
import androidx.compose.material.icons.filled.ErrorOutline
import androidx.compose.material.icons.filled.WorkspacePremium
import androidx.compose.material3.ElevatedCard
import androidx.compose.material3.Icon
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import com.sangam.app.network.ApiClient
import com.sangam.app.network.SubscriptionDto

/**
 * Indian digit grouping: 1999 -> "1,999", 100000 -> "1,00,000", 12345678 -> "1,23,45,678".
 * Used for rupees and minutes alike.
 */
fun indianGrouping(value: Long): String {
    val negative = value < 0
    val digits = kotlin.math.abs(value).toString()
    if (digits.length <= 3) return if (negative) "-$digits" else digits
    val last3 = digits.takeLast(3)
    var rest = digits.dropLast(3)
    val groups = ArrayList<String>()
    while (rest.length > 2) {
        groups.add(0, rest.takeLast(2))
        rest = rest.dropLast(2)
    }
    if (rest.isNotEmpty()) groups.add(0, rest)
    val text = groups.joinToString(",") + "," + last3
    return if (negative) "-$text" else text
}

/** Paise to the rupee figure without the "Rs" prefix: 199900 -> "1,999"; 199950 -> "1,999.50". */
fun rupeesFromPaise(paise: Long): String {
    val rupees = paise / 100
    val rest = kotlin.math.abs(paise % 100)
    val whole = indianGrouping(rupees)
    return if (rest == 0L) whole else whole + "." + rest.toString().padStart(2, '0')
}

/**
 * One-line plan summary for the dashboard ("Starter plan, 120 of 500 minutes used").
 * Loads the subscription itself and shows nothing at all when that fails for any reason,
 * including the billing routes not being deployed yet: the dashboard must never show a
 * broken card.
 */
@Composable
fun PlanUsageCard(onOpenPlan: () -> Unit) {
    var sub by remember { mutableStateOf<SubscriptionDto?>(null) }
    LaunchedEffect(Unit) {
        sub = try {
            ApiClient.productApi.subscription()
        } catch (_: Exception) {
            null
        }
    }
    val s = sub ?: return

    val used = indianGrouping((s.minutes_used ?: 0).toLong())
    val included = s.minutes_included?.takeIf { it > 0 }
    val name = s.plan_name?.takeIf { it.isNotBlank() }
    val pastDue = s.status == "past_due" || s.status == "pending_payment"
    val line = when {
        s.status == "none" || name == null -> str(R.string.billing_usage_none)
        pastDue -> str(R.string.billing_usage_past_due, name)
        s.status == "trial" && included != null ->
            str(R.string.billing_usage_trial, name, used, indianGrouping(included.toLong()))
        included != null -> str(R.string.billing_usage_summary, name, used, indianGrouping(included.toLong()))
        else -> str(R.string.billing_usage_summary_no_limit, name, used)
    }
    val openLabel = str(R.string.billing_usage_open_a11y)

    ElevatedCard(
        onClick = onOpenPlan,
        modifier = Modifier
            .fillMaxWidth()
            .semantics { contentDescription = "$line. $openLabel" },
    ) {
        Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                Icon(
                    if (pastDue) Icons.Default.ErrorOutline else Icons.Default.WorkspacePremium,
                    contentDescription = null,
                    tint = if (pastDue) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurfaceVariant,
                )
                Text(
                    line,
                    style = MaterialTheme.typography.bodyLarge,
                    color = if (pastDue) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurface,
                    modifier = Modifier.weight(1f),
                )
                Icon(
                    Icons.AutoMirrored.Filled.KeyboardArrowRight,
                    contentDescription = null,
                    tint = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            if (included != null && !pastDue && s.status != "none") {
                LinearProgressIndicator(
                    progress = { ((s.minutes_used ?: 0).toFloat() / included).coerceIn(0f, 1f) },
                    modifier = Modifier.fillMaxWidth(),
                )
            }
        }
    }
}
