package com.sangam.app.ui.screens

import android.content.Intent
import com.sangam.app.R
import com.sangam.app.ui.components.str
import android.net.Uri
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.sangam.app.network.*
import com.sangam.app.ui.components.PrimaryButton
import com.sangam.app.ui.components.SecondaryButton
import com.sangam.app.ui.components.friendlyError
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

/** The browser owns the KYC session. A return to the app never proves verification. */
@Composable
internal fun ReceptionistSetup(language: String, onSaved: (Desk) -> Unit) {
    val context = LocalContext.current
    val api = ApiClient.onboardingApi
    val scope = rememberCoroutineScope()
    var desk by remember { mutableStateOf(Desk()) }
    var website by rememberSaveable { mutableStateOf("") }
    var description by rememberSaveable { mutableStateOf("") }
    var name by rememberSaveable { mutableStateOf("") }
    var message by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    var preview by rememberSaveable { mutableStateOf<DeskPreview?>(null) }
    var question by rememberSaveable { mutableStateOf("") }
    var reply by remember { mutableStateOf("") }
    var email by rememberSaveable { mutableStateOf("") }
    var kind by rememberSaveable { mutableStateOf("individual") }
    var menu by remember { mutableStateOf(false) }
    val kinds = mapOf(
        "individual" to "Individual or eligible sole owner", "proprietorship" to "Proprietorship",
        "partnership" to "Partnership", "llp" to "LLP", "private_limited" to "Private limited",
        "public_limited" to "Public limited", "trust" to "Trust", "society" to "Society",
    )
    val full = Modifier.fillMaxWidth()

    fun show(value: Desk) {
        desk = value
        name = value.business_name ?: name
        onSaved(value)
    }
    fun runAction(block: suspend () -> Unit) {
        if (busy) return
        busy = true
        message = ""
        scope.launch {
            try {
                block()
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                message = if (e is retrofit2.HttpException && e.code() == 403)
                    "An approved plan is required for a public number. Your answers are saved."
                else friendlyError(e, "update your receptionist")
            } finally {
                busy = false
            }
        }
    }
    LaunchedEffect(Unit) { runAction { show(api.desk()) } }
    LaunchedEffect(desk.state, preview != null) {
        if (preview != null || desk.state !in listOf("verifying", "test_call")) return@LaunchedEffect
        // Verification shares the paid API rate limit with preview and manual checks.
        repeat(18) {
            delay(10_000)
            if (!busy && message.isBlank() && desk.verification_available) runAction {
                show(if (desk.state == "verifying") api.activate() else api.desk())
            }
        }
    }

    Column(full, verticalArrangement = Arrangement.spacedBy(10.dp)) {
        if (desk.agent_id == null || preview != null) {
            OutlinedTextField(website, { website = it }, full, label = { Text(str(R.string.desk_website)) },
                placeholder = { Text("yourbusiness.in") }, singleLine = true, enabled = !busy,
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri))
            OutlinedTextField(description, { description = it }, full, enabled = !busy, minLines = 2,
                label = { Text(str(R.string.desk_describe)) },
                placeholder = { Text("Dental care in Tumakuru\nConsultation fee: ₹500\nSunday: Closed") })
            PrimaryButton(onClick = {
                runAction {
                    val draft = api.preview(DeskSource(website.trim(), description.trim(), language))
                    name = draft.business_name
                    preview = draft
                }
            }, modifier = full, enabled = !busy && (website.isNotBlank() || description.isNotBlank())) {
                Text(if (preview == null) str(R.string.desk_preview) else "Rebuild from these details")
            }
        }
        preview?.let { draft ->
            Text("Review what callers will hear", style = MaterialTheme.typography.titleMedium)
            Text("Your receptionist reads approved answers word for word. Remove anything uncertain.")
            draft.warnings.forEach { Text(it, color = MaterialTheme.colorScheme.error) }
            draft.questions.forEach { Text(it, style = MaterialTheme.typography.bodyMedium) }
            OutlinedTextField(name, { name = it }, full, enabled = !busy, label = { Text("Business name") })
            draft.facts.forEachIndexed { i, fact ->
                val rows = draft.facts
                fun replace(value: PublicAnswer) {
                    preview = draft.copy(facts = rows.toMutableList().apply { set(i, value) })
                }
                OutlinedCard(modifier = full) {
                    Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        Text(fact.source ?: "Your answer", style = MaterialTheme.typography.labelLarge)
                        OutlinedTextField(fact.label, { replace(fact.copy(label = it)) }, full,
                            label = { Text("Question or topic") }, enabled = !busy)
                        OutlinedTextField(fact.value, { replace(fact.copy(value = it)) }, full,
                            label = { Text("Public answer") }, enabled = !busy)
                        TextButton(onClick = {
                            preview = draft.copy(facts = rows.filterIndexed { index, _ -> index != i })
                        }, enabled = !busy) { Text("Remove") }
                    }
                }
            }
            TextButton(onClick = { preview = draft.copy(facts = draft.facts + PublicAnswer()) }, enabled = !busy) {
                Text("+ Add an answer")
            }
            PrimaryButton(onClick = {
                runAction {
                    show(api.approve(DeskApproval(name, language, draft.facts, desk.version, true)))
                    preview = null
                    description = ""
                    website = ""
                    reply = ""
                }
            }, modifier = full, enabled = !busy && name.isNotBlank() && draft.facts.isNotEmpty()
                && draft.facts.all { it.label.isNotBlank() && it.value.isNotBlank() }) {
                Text("Approve answers and try it")
            }
            TextButton(onClick = { preview = null }, enabled = !busy) { Text("Cancel changes") }
        }
        if (desk.agent_id != null && preview == null) {
            Text(desk.greeting.orEmpty(), style = MaterialTheme.typography.titleMedium)
            TextButton(onClick = {
                preview = DeskPreview(name, language, desk.facts, emptyList(), emptyList())
            }, enabled = !busy) { Text("Edit approved answers") }
            OutlinedTextField(question, { question = it }, full, label = { Text("Ask as a caller") })
            SecondaryButton(onClick = {
                runAction {
                    val trial = api.tryDesk(mapOf("text" to question))
                    reply = trial.reply
                    show(trial.desk)
                }
            }, modifier = full, enabled = !busy && question.isNotBlank()) { Text("Test my receptionist") }
            if (reply.isNotBlank()) Text(reply, color = MaterialTheme.colorScheme.primary)
            if (desk.questions.isNotEmpty()) Text("Needs your answer", style = MaterialTheme.typography.titleMedium)
            desk.questions.forEach { q ->
                key(q.id) {
                    var answer by remember { mutableStateOf("") }
                    Text(q.question)
                    OutlinedTextField(answer, { answer = it }, full, label = { Text("Approved public answer") })
                    SecondaryButton(onClick = {
                        runAction {
                            show(api.resolveQuestion(q.id, DeskResolution(answer, desk.version)))
                            reply = ""
                        }
                    }, enabled = !busy && answer.isNotBlank()) { Text("Use on future calls") }
                }
            }
            HorizontalDivider()
            Text("Your dedicated number", style = MaterialTheme.typography.titleMedium)
            when {
                desk.state == "live" -> Text("Live • " + desk.number.orEmpty())
                desk.state == "test_call" -> {
                    Text("Call this number and exchange a few words to check the connection.")
                    SecondaryButton(onClick = {
                        context.startActivity(Intent(Intent.ACTION_DIAL, Uri.fromParts("tel", desk.number, null)))
                    }) { Text("Call " + desk.number.orEmpty()) }
                }
                !desk.verification_available -> Text("Number activation is unavailable. Your answers are saved.")
                desk.state in listOf("creating", "assigning") -> Text("Checking the carrier request. Refresh for updates.")
                else -> {
                    if (desk.state == "verifying") Text("Verification pending. Return here when you finish.")
                    if (desk.state == "correction") Text("The carrier needs a correction. Verify again.")
                    Box {
                        SecondaryButton(onClick = { menu = true }, enabled = !busy) { Text(kinds.getValue(kind)) }
                        DropdownMenu(expanded = menu, onDismissRequest = { menu = false }) {
                            kinds.forEach { (id, label) ->
                                DropdownMenuItem(text = { Text(label) }, onClick = { kind = id; menu = false })
                            }
                        }
                    }
                    OutlinedTextField(email, { email = it }, full, singleLine = true,
                        label = { Text("Business email") }, keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Email))
                    Text("Share your name, email and business type with Vobiz to verify and assign one line. Complete identity checks on its secure page.")
                    PrimaryButton(onClick = {
                        runAction {
                            val result = api.verifyBusiness(BusinessVerification(email.trim(), kind, true))
                            val url = Uri.parse(result.getValue("url"))
                            require(url.scheme == "https" && url.host == "kyc.vobiz.ai")
                            context.startActivity(Intent(Intent.ACTION_VIEW, url))
                            show(api.desk())
                        }
                    }, modifier = full, enabled = !busy && email.contains('@')) { Text("Agree and verify with Vobiz") }
                    if (desk.state == "verifying") {
                        SecondaryButton(onClick = { runAction { show(api.activate()) } }, enabled = !busy) {
                            Text("Check verification and activate")
                        }
                    }
                }
            }
        }
        if (busy) LinearProgressIndicator(modifier = full)
        if (message.isNotBlank()) Text(message, color = MaterialTheme.colorScheme.error)
        if (desk.agent_id != null || message.isNotBlank()) {
            TextButton(onClick = { runAction { show(api.desk()) } }, enabled = !busy && preview == null) {
                Text("Refresh status and questions")
            }
        }
    }
}
