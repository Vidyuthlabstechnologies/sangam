package com.sangam.app.ui.screens

import com.sangam.app.ui.components.SecondaryButton
import com.sangam.app.ui.components.PrimaryButton
import android.content.Context
import android.content.Intent
import android.graphics.BitmapFactory
import android.media.MediaPlayer
import android.net.Uri
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.PickVisualMediaRequest
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.automirrored.filled.VolumeUp
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.liveRegion
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardCapitalization
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import com.sangam.app.ui.components.BackButton
import com.sangam.app.ui.components.friendlyError
import com.sangam.app.R
import com.sangam.app.network.*
import com.sangam.app.ui.theme.*
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

data class MascotOption(
    val id: String,
    val name: String,
    val style: String,
    val tagline: String,
)

val AVAILABLE_MASCOTS = listOf(
    MascotOption("kite", "Kite Master", "Aviator Kite with Headset", "Friendly aviator with a headset"),
    MascotOption("v1", "Mitra", "Minimalist Editorial Ink", "Crisp ink-brush guide on pure white"),
    MascotOption("v2", "Swar", "Ceramic & Obsidian Voice Pod", "Tactile 3D studio hardware aesthetic"),
    MascotOption("v3", "Vani", "Artisan Flat Vector Concierge", "Warm Indian geometric vector receptionist"),
)

val THREE_MASCOTS = AVAILABLE_MASCOTS

val MASCOT_POSES = listOf("idle", "thinking", "victory", "peekaboo", "frozen", "adjudicator")

val VERTICAL_PACK_CHIPS = listOf(
    "b2b_minerals" to "B2B Minerals & Factory",
    "csc_meeseva" to "CSC / MeeSeva Kendra",
    "dental_clinic" to "Dental & OPD Clinic",
    "real_estate" to "Real Estate & Plots",
    "restaurant_cloud" to "Restaurant & Catering",
    "salon_bridal" to "Salon & Bridal Studio",
    "auto_service" to "Auto Service Centre",
    "ca_tax_legal" to "CA, GST & Legal Office",
    "hotel_resort" to "Hotel & Homestay",
    "hardware_tiles" to "Hardware & Tiles Wholesale",
    "jewellery_bullion" to "Jewellery Showroom",
    "personal_vip" to "VIP Personal Secretary",
)

@Composable
fun MascotAvatar(
    mascotId: String,
    pose: String = "idle",
    sizeDp: Int = 56,
) {
    if (mascotId == "kite") {
        val resId = when (pose.lowercase()) {
            "thinking", "scanning" -> R.drawable.mascot_kite_thinking
            "celebration", "victory", "guidance" -> R.drawable.mascot_kite_victory
            "peekaboo" -> R.drawable.mascot_kite_peekaboo
            "frozen" -> R.drawable.mascot_kite_frozen
            "adjudicator" -> R.drawable.mascot_kite_adjudicator
            else -> R.drawable.mascot_kite_idle
        }
        Box(
            modifier = Modifier.size(sizeDp.dp),
            contentAlignment = Alignment.Center,
        ) {
            Image(
                painter = painterResource(resId),
                contentDescription = null,
                contentScale = ContentScale.Fit,
                modifier = Modifier.fillMaxSize(),
            )
        }
        return
    }

    val context = LocalContext.current
    val bitmap = remember(mascotId, pose) {
        try {
            context.assets.open("mascots/${mascotId}_${pose}.jpg").use { stream ->
                BitmapFactory.decodeStream(stream)?.asImageBitmap()
            }
        } catch (_: Exception) {
            null
        }
    }
    Box(
        modifier = Modifier
            .size(sizeDp.dp)
            .clip(RoundedCornerShape(12.dp))
            .background(SangamAlabaster)
            .border(1.dp, SangamBorder, RoundedCornerShape(12.dp)),
        contentAlignment = Alignment.Center,
    ) {
        if (bitmap != null) {
            Image(
                bitmap = bitmap,
                contentDescription = null,
                contentScale = ContentScale.Crop,
                modifier = Modifier.fillMaxSize(),
            )
        } else {
            Icon(
                Icons.Default.RecordVoiceOver,
                contentDescription = null,
                tint = SangamObsidian,
            )
        }
    }
}


/** Languages a caller can be answered in. Labels are in the language itself so owners find theirs. */
val AGENT_LANGUAGES = listOf(
    "hi-IN" to "हिन्दी",
    "en-IN" to "English",
    "kn-IN" to "ಕನ್ನಡ",
    "ta-IN" to "தமிழ்",
    "te-IN" to "తెలుగు",
    "ml-IN" to "മലയാളം",
    "mr-IN" to "मराठी",
    "bn-IN" to "বাংলা",
    "gu-IN" to "ગુજરાતી",
    "pa-IN" to "ਪੰਜਾਬੀ",
    "od-IN" to "ଓଡ଼ିଆ",
)

/** Apps the agent can update after a call. Ids are the backend's toolkit names. */
private val APP_INTEGRATIONS = listOf(
    Triple("WHATSAPP", "WhatsApp", "Send the caller your catalogue, quote or location"),
    Triple("GOOGLESHEETS", "Google Sheets", "Add every caller as a new row"),
    Triple("GOOGLECALENDAR", "Google Calendar", "Book visits and appointments"),
    Triple("TALLY_PRIME", "Tally Prime", "Create a draft sales order"),
    Triple("INDIAMART", "IndiaMART", "Call new IndiaMART leads within a minute"),
    Triple("ZOHO_CRM", "Zoho CRM", "Save the lead and call notes"),
    Triple("SHOPIFY", "Shopify", "Confirm cash-on-delivery orders by phone"),
    Triple("SHIPROCKET", "Shiprocket", "Tell callers where their parcel is"),
    Triple("GMAIL", "Gmail", "Email you a summary after each call"),
    Triple("TELEGRAM", "Telegram", "Message you when a hot lead calls"),
)

private fun dialable(phone: String): String? =
    phone.filter { it.isDigit() || it == '+' }.takeIf { it.count(Char::isDigit) >= 10 }

@OptIn(ExperimentalMaterial3Api::class, ExperimentalLayoutApi::class)
@Composable
fun OnboardingWizardScreen(
    onBack: () -> Unit = {},
    onOpenCallInbox: () -> Unit = {},
    onAccountDeleted: () -> Unit = {},
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val prefs = remember { context.getSharedPreferences("sangamitra_prefs", Context.MODE_PRIVATE) }

    var selectedMascot by remember { mutableStateOf(prefs.getString("selected_mascot", "kite") ?: "kite") }
    var currentPose by remember { mutableStateOf("idle") }
    var selectedPack by remember { mutableStateOf<String?>(null) }
    var selectedLanguage by remember { mutableStateOf(prefs.getString("agent_language", "hi-IN") ?: "hi-IN") }
    var targetUrl by remember { mutableStateOf("") }
    var urlError by remember { mutableStateOf<String?>(null) }
    var description by remember { mutableStateOf("") }
    var statusBanner by remember {
        mutableStateOf("Paste your website or Google Maps link, or describe your business, and we'll build your agent.")
    }
    var isBusy by remember { mutableStateOf(false) }

    // Live provisioned agent state. Null means "not set up yet".
    var deployedPhone by remember { mutableStateOf<String?>(null) }
    var deployedBusiness by remember { mutableStateOf<String?>(null) }
    var defaultLanguage by remember { mutableStateOf<String?>(null) }

    var playingAudioAsset by remember { mutableStateOf<String?>(null) }
    var mediaPlayer by remember { mutableStateOf<MediaPlayer?>(null) }


    LaunchedEffect(Unit) {
        try {
            val w = ApiClient.onboardingApi.getMyBusiness()
            (w["assigned_did"] as? String)?.takeIf { it.isNotBlank() }?.let { deployedPhone = it }
            (w["business_name"] as? String)?.takeIf { it.isNotBlank() }?.let { deployedBusiness = it }
            (w["primary_language"] as? String)?.takeIf { it.isNotBlank() }?.let { code ->
                defaultLanguage = code
                // Show the business's saved language, not Hindi, until the owner picks one here.
                if (!prefs.contains("agent_language") && AGENT_LANGUAGES.any { it.first == code }) {
                    selectedLanguage = code
                }
            }
        } catch (e: Exception) {
            statusBanner = friendlyError(e, "load your agent")
        }
    }

    var showDeleteConfirmDialog by remember { mutableStateOf(false) }
    var showReportAiDialog by remember { mutableStateOf(false) }
    var showForwardOffDialog by remember { mutableStateOf(false) }

    // Nothing is connected until the owner turns it on here.
    val connectedTools = remember { mutableStateMapOf<String, Boolean>() }

    DisposableEffect(Unit) {
        onDispose { mediaPlayer?.release() }
    }

    // Tablets and some work profiles have no dialer; that must not crash the app.
    fun openDialer(uri: String) {
        try {
            context.startActivity(Intent(Intent.ACTION_DIAL, Uri.parse(uri)))
        } catch (_: android.content.ActivityNotFoundException) {
            statusBanner = "This device cannot place phone calls. Use your phone to dial."
        }
    }

    fun playVoiceSample(assetPath: String, label: String) {
        try {
            mediaPlayer?.release()
            if (playingAudioAsset == assetPath) {
                playingAudioAsset = null
                return
            }
            val afd = context.assets.openFd(assetPath)
            val mp = MediaPlayer().apply {
                setDataSource(afd.fileDescriptor, afd.startOffset, afd.length)
                afd.close()
                prepare()
                setOnCompletionListener { playingAudioAsset = null }
                start()
            }
            mediaPlayer = mp
            playingAudioAsset = assetPath
            currentPose = "guidance"
            statusBanner = "Playing a $label sample call."
        } catch (_: Exception) {
            playingAudioAsset = null
        }
    }

    fun buildFromUrl() {
        val url = targetUrl.trim().let { if (it.isNotEmpty() && !it.contains("://")) "https://$it" else it }
        if (url.isEmpty() || !android.util.Patterns.WEB_URL.matcher(url).matches()) {
            urlError = "Enter a link like yourshop.in or a Google Maps link."
            return
        }
        urlError = null
        scope.launch {
            isBusy = true
            currentPose = "scanning"
            statusBanner = "Reading your page and building your agent. This takes about a minute."
            try {
                val res = ApiClient.onboardingApi.ingestUrl(
                    UrlIngestRequestDto(
                        url = url,
                        languages = listOf(selectedLanguage, "en-IN").distinct(),
                        mascot_id = selectedMascot,
                        category_id = selectedPack,
                    )
                )
                currentPose = "celebration"
                val biz = res["business_name"]?.toString()?.takeIf { it.isNotBlank() }
                if (biz != null) deployedBusiness = biz
                statusBanner = deployedPhone?.let { "Your agent for ${biz ?: "your business"} is updated. Calls to $it use it now." }
                    ?: "Your agent for ${biz ?: "your business"} is ready. We will set up your business number and switch on live calling."
            } catch (e: Exception) {
                currentPose = "guidance"
                statusBanner = friendlyError(e, "read that link")
            } finally {
                isBusy = false
            }
        }
    }

    fun buildFromDescription() {
        val text = description.trim()
        if (text.length < 20) {
            statusBanner = "Write a sentence or two about what you sell, your timings and your area."
            return
        }
        scope.launch {
            isBusy = true
            currentPose = "listening"
            statusBanner = "Building your agent from your description..."
            try {
                ApiClient.onboardingApi.ingestVoice(
                    VoiceNarrationRequestDto(
                        transcript = text,
                        language_code = selectedLanguage,
                        mascot_id = selectedMascot,
                    )
                )
                currentPose = "celebration"
                // A business that already has its number is live; say so instead of promising setup.
                statusBanner = deployedPhone?.let { "Your agent is updated. Calls to $it use it now." }
                    ?: "Your agent is ready. We will set up your business number and switch on live calling."
            } catch (e: Exception) {
                currentPose = "guidance"
                statusBanner = friendlyError(e, "build your agent")
            }
            isBusy = false
        }
    }

    if (showDeleteConfirmDialog) {
        AlertDialog(
            onDismissRequest = { showDeleteConfirmDialog = false },
            title = { Text("Delete your account?") },
            text = {
                Text(
                    "This permanently deletes your profile, call recordings, call balance and connected apps, " +
                        "and releases your agent's phone number. This cannot be undone."
                )
            },
            confirmButton = {
                PrimaryButton(
                    onClick = {
                        showDeleteConfirmDialog = false
                        scope.launch {
                            val actorId = TokenManager.getActorId()
                            if (actorId.isNullOrBlank()) {
                                statusBanner = "Sign in again before deleting this account."
                                return@launch
                            }
                            try {
                                ApiClient.onboardingApi.deleteAccount(actorId)
                                FirebaseSession.deleteLoginAndSignOut(context)
                                onAccountDeleted()
                            } catch (e: Exception) {
                                statusBanner = friendlyError(e, "delete the account")
                            }
                        }
                    },
                    colors = ButtonDefaults.buttonColors(containerColor = SangamCrimson),
                ) {
                    Text("Delete permanently")
                }
            },
            dismissButton = {
                SecondaryButton(onClick = { showDeleteConfirmDialog = false }) {
                    Text("Cancel")
                }
            },
        )
    }

    if (showReportAiDialog) {
        AlertDialog(
            onDismissRequest = { showReportAiDialog = false },
            title = { Text("Report a wrong answer") },
            text = {
                Text("Tell us the agent quoted a wrong price, switched to the wrong language, or said something inappropriate. Our team reviews every report.")
            },
            confirmButton = {
                PrimaryButton(
                    onClick = {
                        showReportAiDialog = false
                        scope.launch {
                            try {
                                ApiClient.onboardingApi.reportAiOutput(
                                    AiReportRequestDto(
                                        user_id = TokenManager.getActorId() ?: "",
                                        call_id = "call_live_verify",
                                        reason = "User flagged utterance for guardrail tuning",
                                    )
                                )
                                statusBanner = "Thanks. Your report was sent for review."
                            } catch (e: Exception) {
                                statusBanner = friendlyError(e, "send the report")
                            }
                        }
                    },
                ) {
                    Text("Send report")
                }
            },
            dismissButton = {
                SecondaryButton(onClick = { showReportAiDialog = false }) {
                    Text("Cancel")
                }
            },
        )
    }

    if (showForwardOffDialog) {
        AlertDialog(
            onDismissRequest = { showForwardOffDialog = false },
            title = { Text("Turn off call forwarding?") },
            text = {
                Text("Your phone dials ##002#, which turns off all call forwarding on this SIM, including any you set up before Sangamitra. Missed calls will no longer reach your agent.")
            },
            confirmButton = {
                PrimaryButton(onClick = {
                    showForwardOffDialog = false
                    openDialer("tel:" + Uri.encode("##002#"))
                }) { Text("Open dialer") }
            },
            dismissButton = {
                SecondaryButton(onClick = { showForwardOffDialog = false }) { Text("Cancel") }
            },
        )
    }

    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text("Voice agent", maxLines = 1, overflow = TextOverflow.Ellipsis) },
                navigationIcon = { BackButton(onBack) },
                actions = {
                    IconButton(onClick = onOpenCallInbox) {
                        Icon(Icons.Default.Inbox, contentDescription = "Call inbox")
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
                .padding(padding),
            contentPadding = PaddingValues(start = 16.dp, end = 16.dp, top = 4.dp, bottom = 32.dp),
            verticalArrangement = Arrangement.spacedBy(16.dp),
        ) {
            // Status line: the one place every action reports back, read aloud by TalkBack.
            item {
                Surface(
                    color = SangamAlabaster,
                    shape = RoundedCornerShape(12.dp),
                    border = BorderStroke(1.dp, SangamBorder),
                    modifier = Modifier
                        .fillMaxWidth()
                        .semantics { liveRegion = LiveRegionMode.Polite },
                ) {
                    Row(
                        modifier = Modifier.padding(12.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(12.dp),
                    ) {
                        MascotAvatar(mascotId = selectedMascot, pose = currentPose, sizeDp = 48)
                        Text(
                            statusBanner,
                            style = MaterialTheme.typography.bodyMedium,
                            color = SangamObsidian,
                            modifier = Modifier.weight(1f),
                        )
                        if (isBusy) {
                            CircularProgressIndicator(modifier = Modifier.size(20.dp), strokeWidth = 2.dp)
                        }
                    }
                }
            }

            // 1. Business details
            item {
                SetupSection(step = "Step 1", title = "Tell us about your business") {
                    Text("Your agent answers in", style = MaterialTheme.typography.labelLarge, color = SangamZinc)
                    FlowRow(
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                        verticalArrangement = Arrangement.spacedBy(0.dp),
                    ) {
                        AGENT_LANGUAGES.forEach { (code, label) ->
                            FilterChip(
                                selected = selectedLanguage == code,
                                onClick = {
                                    selectedLanguage = code
                                    prefs.edit().putString("agent_language", code).apply()
                                },
                                label = { Text(label) },
                            )
                        }
                    }

                    OutlinedTextField(
                        value = targetUrl,
                        onValueChange = { targetUrl = it; urlError = null },
                        label = { Text("Website or Google Maps link") },
                        placeholder = { Text("yourshop.in") },
                        leadingIcon = { Icon(Icons.Default.Language, contentDescription = null) },
                        isError = urlError != null,
                        supportingText = urlError?.let { msg -> { Text(msg) } },
                        modifier = Modifier.fillMaxWidth(),
                        singleLine = true,
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri, imeAction = ImeAction.Go),
                        keyboardActions = KeyboardActions(onGo = { if (!isBusy) buildFromUrl() }),
                    )
                    PrimaryButton(
                        onClick = { buildFromUrl() },
                        enabled = !isBusy,
                        modifier = Modifier
                            .fillMaxWidth()
                            .heightIn(min = 48.dp),
                    ) {
                        Icon(Icons.Default.Bolt, contentDescription = null, modifier = Modifier.size(18.dp))
                        Spacer(Modifier.width(8.dp))
                        Text("Build my agent from this link")
                    }

                    Text(
                        "No website? Describe your business instead.",
                        style = MaterialTheme.typography.bodyMedium,
                        color = SangamZinc,
                    )
                    OutlinedTextField(
                        value = description,
                        onValueChange = { description = it },
                        label = { Text("What you sell, timings, area") },
                        modifier = Modifier.fillMaxWidth(),
                        minLines = 2,
                        keyboardOptions = KeyboardOptions(capitalization = KeyboardCapitalization.Sentences),
                    )
                    SecondaryButton(
                        onClick = { buildFromDescription() },
                        enabled = !isBusy,
                        modifier = Modifier
                            .fillMaxWidth()
                            .heightIn(min = 48.dp),
                    ) {
                        Text("Build from my description")
                    }

                    Text("Type of business (optional)", style = MaterialTheme.typography.labelLarge, color = SangamZinc)
                    // Wraps instead of scrolling sideways: half-cut chips hid that more existed.
                    FlowRow(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        VERTICAL_PACK_CHIPS.forEach { (packId, packTitle) ->
                            FilterChip(
                                selected = selectedPack == packId,
                                onClick = { selectedPack = if (selectedPack == packId) null else packId },
                                label = { Text(packTitle) },
                            )
                        }
                    }
                }
            }

            // 2. Look and voice
            item {
                SetupSection(step = "Step 2", title = "Choose how your agent looks") {
                    // Two per row: four in a row squeezes names into one letter per line on small phones.
                    AVAILABLE_MASCOTS.chunked(2).forEach { pair ->
                        Row(
                            modifier = Modifier
                                .fillMaxWidth()
                                .height(IntrinsicSize.Min),
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            pair.forEach { mascot ->
                                val selected = selectedMascot == mascot.id
                                OutlinedCard(
                                    modifier = Modifier
                                        .weight(1f)
                                        .fillMaxHeight()
                                        .selectable(
                                            selected = selected,
                                            role = Role.RadioButton,
                                            onClick = {
                                                selectedMascot = mascot.id
                                                currentPose = "idle"
                                                prefs.edit().putString("selected_mascot", mascot.id).apply()
                                            },
                                        ),
                                    colors = CardDefaults.outlinedCardColors(
                                        containerColor = if (selected) SangamObsidian else SangamAlabaster,
                                    ),
                                    border = BorderStroke(
                                        width = if (selected) 2.dp else 1.dp,
                                        color = if (selected) SangamObsidian else SangamBorder,
                                    ),
                                ) {
                                    Row(
                                        modifier = Modifier.padding(10.dp),
                                        verticalAlignment = Alignment.CenterVertically,
                                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                                    ) {
                                        MascotAvatar(mascotId = mascot.id, pose = "idle", sizeDp = 40)
                                        Text(
                                            mascot.name,
                                            fontWeight = FontWeight.Bold,
                                            color = if (selected) SangamPureWhite else SangamObsidian,
                                            maxLines = 2,
                                            modifier = Modifier.weight(1f),
                                        )
                                    }
                                }
                            }
                        }
                    }

                    Text("Hear a sample call", style = MaterialTheme.typography.labelLarge, color = SangamZinc)
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        listOf(
                            Triple("audio/abhishek_kn.wav", "Kannada", "ಕನ್ನಡ"),
                            Triple("audio/abhishek_ml.wav", "Malayalam", "മലയാളം"),
                            Triple("audio/abhishek_te.wav", "Telugu", "తెలుగు"),
                        ).forEach { (asset, langName, nativeLabel) ->
                            val isPlaying = playingAudioAsset == asset
                            SecondaryButton(
                                onClick = { playVoiceSample(asset, langName) },
                                modifier = Modifier.semantics {
                                    contentDescription = (if (isPlaying) "Stop " else "Play ") + "$langName sample"
                                },
                            ) {
                                Icon(
                                    if (isPlaying) Icons.Default.Stop else Icons.AutoMirrored.Filled.VolumeUp,
                                    contentDescription = null,
                                    modifier = Modifier.size(16.dp),
                                )
                                Spacer(Modifier.width(6.dp))
                                Text(nativeLabel)
                            }
                        }
                    }
                }
            }

            // 3. Going live (no in-app purchases; the team sets up the number)
            item {
                SetupSection(step = "Step 3", title = "Go live") {
                    Text(
                        if (deployedPhone != null) "Your business number is live." else "Get your business number",
                        style = MaterialTheme.typography.titleMedium,
                        fontWeight = FontWeight.SemiBold,
                    )
                    Text(
                        "The Sangamitra team assigns your dedicated +91 number and links your agent to it. " +
                            "Write to us and we will set it up. Nothing is charged in the app.",
                        style = MaterialTheme.typography.bodySmall,
                        color = SangamZinc,
                    )
                    SecondaryButton(
                        onClick = {
                            val subject = "Sangamitra: set up my business number"
                            val body = "Business: ${deployedBusiness ?: ""}\nAccount: ${TokenManager.getActorId() ?: ""}"
                            val intent = Intent(Intent.ACTION_SENDTO, Uri.parse("mailto:$SUPPORT_EMAIL")).apply {
                                putExtra(Intent.EXTRA_SUBJECT, subject)
                                putExtra(Intent.EXTRA_TEXT, body)
                            }
                            try {
                                context.startActivity(intent)
                            } catch (_: Exception) {
                                statusBanner = "Write to $SUPPORT_EMAIL to get your number."
                            }
                        },
                        modifier = Modifier
                            .fillMaxWidth()
                            .heightIn(min = 48.dp),
                    ) {
                        Text("Email us to go live")
                    }
                }
            }

            // 4. The number and call forwarding
            item {
                val phone = deployedPhone
                val dial = phone?.let(::dialable)
                OutlinedCard(
                    colors = CardDefaults.outlinedCardColors(containerColor = SangamObsidian),
                    border = BorderStroke(1.dp, SangamObsidian),
                ) {
                    Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Text(
                                "Step 4 · Your agent's number",
                                style = MaterialTheme.typography.labelLarge,
                                color = Color(0xFFD4D4D8),
                                modifier = Modifier.weight(1f),
                            )
                            Surface(color = SangamPureWhite, shape = RoundedCornerShape(4.dp)) {
                                Text(
                                    if (phone != null) "LIVE" else "NOT LIVE",
                                    color = SangamObsidian,
                                    style = MaterialTheme.typography.labelSmall,
                                    fontWeight = FontWeight.Bold,
                                    maxLines = 1,
                                    modifier = Modifier.padding(horizontal = 6.dp, vertical = 2.dp),
                                )
                            }
                        }
                        Text(
                            phone ?: "No number yet",
                            style = MaterialTheme.typography.headlineLarge,
                            color = SangamPureWhite,
                            fontFamily = if (phone != null) FontFamily.Monospace else FontFamily.Default,
                        )
                        Text(
                            if (phone == null) {
                                "Your dedicated +91 number appears here once the team sets it up."
                            } else {
                                listOfNotNull(
                                    deployedBusiness,
                                    defaultLanguage?.let { code -> AGENT_LANGUAGES.firstOrNull { it.first == code }?.second ?: code },
                                ).joinToString(" · ")
                            },
                            style = MaterialTheme.typography.bodyMedium,
                            color = Color(0xFFD4D4D8),
                        )
                        if (dial != null) {
                            PrimaryButton(
                                onClick = { openDialer("tel:" + Uri.encode(dial)) },
                                colors = ButtonDefaults.buttonColors(
                                    containerColor = SangamPureWhite,
                                    contentColor = SangamObsidian,
                                ),
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .heightIn(min = 48.dp),
                            ) {
                                Icon(Icons.Default.Call, contentDescription = null, modifier = Modifier.size(18.dp))
                                Spacer(Modifier.width(8.dp))
                                Text("Call my agent to test it")
                            }
                            Text(
                                "Send missed calls on your own SIM to your agent:",
                                style = MaterialTheme.typography.bodySmall,
                                color = Color(0xFFD4D4D8),
                            )
                            FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                SecondaryButton(
                                    onClick = {
                                        // *61* forwards unanswered calls only; busy and switched-off still ring the owner.
                                        // Full +91 form: a bare 10-digit landline DID (80xxxxxxxx) is not
                                        // dialable from a mobile without its 0, while +91 works on every network.
                                        openDialer("tel:" + Uri.encode("*61*$dial#"))
                                    },
                                    colors = ButtonDefaults.outlinedButtonColors(contentColor = SangamPureWhite),
                                    border = BorderStroke(1.dp, Color(0xFF71717A)),
                                ) {
                                    Icon(Icons.Default.PhoneForwarded, contentDescription = null, modifier = Modifier.size(18.dp))
                                    Spacer(Modifier.width(6.dp))
                                    Text("Turn on forwarding")
                                }
                                SecondaryButton(
                                    onClick = { showForwardOffDialog = true },
                                    colors = ButtonDefaults.outlinedButtonColors(contentColor = SangamPureWhite),
                                    border = BorderStroke(1.dp, Color(0xFF71717A)),
                                ) {
                                    Text("Turn off")
                                }
                            }
                        }
                    }
                }
            }

            // 5. Connected apps
            item {
                SetupSection(step = "Optional", title = "Connect your apps") {
                    Text(
                        "After each call, your agent can update these for you.",
                        style = MaterialTheme.typography.bodyMedium,
                        color = SangamZinc,
                    )
                    APP_INTEGRATIONS.forEach { (toolkit, name, blurb) ->
                        val enabled = connectedTools[toolkit] == true
                        Row(
                            modifier = Modifier
                                .fillMaxWidth()
                                .toggleable(
                                    value = enabled,
                                    role = Role.Switch,
                                    onValueChange = { checked ->
                                        connectedTools[toolkit] = checked
                                        scope.launch {
                                            try {
                                                ApiClient.onboardingApi.connectComposioTool(
                                                    ComposioConnectRequestDto(
                                                        user_id = TokenManager.getActorId() ?: "",
                                                        toolkit = toolkit,
                                                    )
                                                )
                                            } catch (e: Exception) {
                                                connectedTools[toolkit] = !checked
                                                statusBanner = friendlyError(e, "connect $name")
                                            }
                                        }
                                    },
                                )
                                .padding(vertical = 6.dp),
                            horizontalArrangement = Arrangement.spacedBy(12.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Column(Modifier.weight(1f)) {
                                Text(name, fontWeight = FontWeight.SemiBold)
                                Text(blurb, style = MaterialTheme.typography.bodySmall, color = SangamZinc)
                            }
                            // The whole row toggles, so the switch itself is not a separate touch target.
                            Switch(checked = enabled, onCheckedChange = null)
                        }
                    }
                }
            }

            // 7. Account and safety (Play policy: report AI output, delete account)
            item {
                SetupSection(step = "Account", title = "Safety and privacy") {
                    SecondaryButton(
                        onClick = { showReportAiDialog = true },
                        modifier = Modifier
                            .fillMaxWidth()
                            .heightIn(min = 48.dp),
                    ) {
                        Icon(Icons.Default.Flag, contentDescription = null, modifier = Modifier.size(16.dp))
                        Spacer(Modifier.width(6.dp))
                        Text("Report a wrong answer")
                    }
                    SecondaryButton(
                        onClick = { showDeleteConfirmDialog = true },
                        colors = ButtonDefaults.outlinedButtonColors(contentColor = SangamCrimson),
                        modifier = Modifier
                            .fillMaxWidth()
                            .heightIn(min = 48.dp),
                    ) {
                        Icon(Icons.Default.DeleteOutline, contentDescription = null, modifier = Modifier.size(16.dp))
                        Spacer(Modifier.width(6.dp))
                        Text("Delete account")
                    }
                }
            }
        }
    }
}

/** A titled card. The step label is a heading for TalkBack's heading navigation. */
@Composable
private fun SetupSection(step: String, title: String, content: @Composable ColumnScope.() -> Unit) {
    OutlinedCard(
        colors = CardDefaults.outlinedCardColors(containerColor = SangamPureWhite),
        border = BorderStroke(1.dp, SangamBorder),
    ) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
            Column(Modifier.semantics(mergeDescendants = true) { heading() }) {
                Text(step.uppercase(), style = MaterialTheme.typography.labelLarge, color = SangamZinc)
                Text(title, style = MaterialTheme.typography.titleLarge)
            }
            content()
        }
    }
}

/** Where a business asks to go live. Same mailbox as the legal pages (LEGAL_CONTACT_EMAIL). */
private const val SUPPORT_EMAIL = "info@mldynamic.com"
