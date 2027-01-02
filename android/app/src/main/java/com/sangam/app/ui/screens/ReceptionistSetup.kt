package com.sangam.app.ui.screens

import android.content.Intent
import androidx.compose.foundation.background
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.semantics.*
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.platform.LocalFocusManager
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
internal fun ReceptionistSetup(language: String, avatar: @Composable () -> Unit, languagePicker: @Composable () -> Unit, onSaved: (Desk) -> Unit) {
    val context = LocalContext.current
    val focus = LocalFocusManager.current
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
        if (preview == null) name = value.business_name ?: name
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

    val editing = preview != null
    val initial = !editing && desk.agent_id == null
    val phase = if (initial) 1 else if (editing) 2 else 3
    val accent = Color(0xFFFFBC58)
    val shape = RoundedCornerShape(16.dp)
    Column(full, verticalArrangement = Arrangement.spacedBy(12.dp)) {
        Column(full.background(Brush.linearGradient(listOf(Color(0xFF102F3A), Color(0xFF10202E))),
            RoundedCornerShape(22.dp)).padding(18.dp), verticalArrangement = Arrangement.spacedBy(14.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(5.dp)) {
                    val live = desk.state == "live" && !editing
                    Text(if (live) str(R.string.live) else str(when (phase) {
                        1 -> R.string.step_1
                        2 -> R.string.step_2
                        else -> R.string.step_3
                    }) + " / 3", color = accent, style = MaterialTheme.typography.labelLarge)
                    Text(when {
                        initial -> str(R.string.tell_us_about_your_business)
                        editing -> str(R.string.desk_review)
                        else -> desk.business_name.orEmpty()
                    }, Modifier.semantics { heading() }, style = MaterialTheme.typography.titleLarge,
                        fontWeight = FontWeight.Bold, color = Color.White)
                }
                Spacer(Modifier.width(8.dp))
                avatar()
            }
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                repeat(3) { index ->
                    Spacer(Modifier.weight(1f).height(4.dp).background(
                        if (index < phase) accent else Color.White.copy(alpha = .24f), shape))
                }
            }
        }
        if (busy) LinearProgressIndicator(modifier = full)
        if (initial) {
            Text(str(R.string.desk_hint), style = MaterialTheme.typography.bodyMedium)
            OutlinedTextField(description, { description = it }, full, enabled = !busy, minLines = 3,
                maxLines = 7, shape = shape, label = { Text(str(R.string.desk_describe)) },
                placeholder = { Text(str(R.string.desk_example)) })
            OutlinedTextField(website, { website = it }, full, label = { Text(str(R.string.desk_website)) },
                leadingIcon = { Icon(Icons.Default.Link, null) }, shape = shape,
                placeholder = { Text("yourbusiness.in") }, singleLine = true, enabled = !busy,
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri))
            languagePicker()
            PrimaryButton(onClick = {
                runAction {
                    focus.clearFocus()
                    val draft = api.preview(DeskSource(website.trim(), description.trim(), language))
                    name = draft.business_name
                    preview = draft
                }
            }, modifier = full, enabled = !busy && (website.isNotBlank() || description.isNotBlank())) {
                Text(str(R.string.desk_preview))
                Spacer(Modifier.width(8.dp))
                Icon(Icons.Default.KeyboardArrowRight, null)
            }
        }
        preview?.let { draft ->
            languagePicker()
            Text("Your receptionist reads approved answers word for word. Remove anything uncertain.")
            draft.warnings.forEach { Text(it, color = MaterialTheme.colorScheme.error) }
            draft.questions.forEach { Text(it, style = MaterialTheme.typography.bodyMedium) }
            OutlinedTextField(name, { name = it }, full, enabled = !busy, label = { Text(str(R.string.bs_business_name)) })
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
            TextButton(onClick = {
                name = desk.business_name.orEmpty()
                preview = null
                message = ""
            }, enabled = !busy) { Text(str(R.string.cancel)) }
        }
        if (desk.agent_id != null && preview == null) {
            Surface(shape = shape, color = MaterialTheme.colorScheme.surfaceVariant) {
                Text(desk.greeting.orEmpty(), full.padding(16.dp), style = MaterialTheme.typography.bodyLarge)
            }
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
            }, modifier = full, enabled = !busy && question.isNotBlank()) { Text(str(R.string.test_your_agent)) }
            if (reply.isNotBlank()) Surface(shape = shape, color = Color(0xFFFFF1D7)) {
                Text(reply, full.semantics { liveRegion = LiveRegionMode.Polite }.padding(16.dp),
                    color = Color(0xFF392508))
            }
            if (desk.questions.isNotEmpty()) Text(str(R.string.desk_pending) + " · " + desk.questions.size, style = MaterialTheme.typography.titleMedium)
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
            Text(str(R.string.bs_phone_number), style = MaterialTheme.typography.titleLarge)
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
        if (message.isNotBlank()) Text(message, color = MaterialTheme.colorScheme.error)
        if (desk.agent_id != null || message.isNotBlank()) {
            TextButton(onClick = { runAction { show(api.desk()) } }, enabled = !busy && preview == null) {
                Text("Refresh status and questions")
            }
        }
    }
}
