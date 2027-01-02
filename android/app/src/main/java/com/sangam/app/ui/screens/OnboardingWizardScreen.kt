package com.sangam.app.ui.screens

import com.sangam.app.ui.components.displayPhone
import com.sangam.app.ui.components.str
import com.sangam.app.ui.components.FitText

import com.sangam.app.ui.components.SecondaryButton
import com.sangam.app.ui.components.PrimaryButton
import android.app.Activity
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
import com.android.billingclient.api.BillingClient
import com.android.billingclient.api.ProductDetails
import com.sangam.app.BuildConfig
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
    "b2b_minerals" to R.string.pack_b2b_minerals,
    "csc_meeseva" to R.string.pack_csc_meeseva,
    "dental_clinic" to R.string.pack_dental_clinic,
    "real_estate" to R.string.pack_real_estate,
    "restaurant_cloud" to R.string.pack_restaurant_cloud,
    "salon_bridal" to R.string.pack_salon_bridal,
    "auto_service" to R.string.pack_auto_service,
    "ca_tax_legal" to R.string.pack_ca_tax_legal,
    "hotel_resort" to R.string.pack_hotel_resort,
    "hardware_tiles" to R.string.pack_hardware_tiles,
    "jewellery_bullion" to R.string.pack_jewellery_bullion,
    "personal_vip" to R.string.pack_personal_vip,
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
    Triple("WHATSAPP", "WhatsApp", R.string.app_whatsapp),
    Triple("GOOGLESHEETS", "Google Sheets", R.string.app_googlesheets),
    Triple("GOOGLECALENDAR", "Google Calendar", R.string.app_googlecalendar),
    Triple("TALLY_PRIME", "Tally Prime", R.string.app_tally_prime),
    Triple("INDIAMART", "IndiaMART", R.string.app_indiamart),
    Triple("ZOHO_CRM", "Zoho CRM", R.string.app_zoho_crm),
    Triple("SHOPIFY", "Shopify", R.string.app_shopify),
    Triple("SHIPROCKET", "Shiprocket", R.string.app_shiprocket),
    Triple("GMAIL", "Gmail", R.string.app_gmail),
    Triple("TELEGRAM", "Telegram", R.string.app_telegram),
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
    // Until the owner picks one: the business's language if known, else the app's own language.
    val pickedLanguage = remember { prefs.getString("agent_language", null) }
    val ui = androidx.compose.ui.platform.LocalConfiguration.current.locales[0].language.let { if (it == "or") "od" else it }
    var selectedLanguage by remember {
        mutableStateOf(pickedLanguage ?: AGENT_LANGUAGES.firstOrNull { it.first.startsWith("$ui-") }?.first ?: "hi-IN")
    }
    var targetUrl by remember { mutableStateOf("") }
    var urlError by remember { mutableStateOf<String?>(null) }
    var description by remember { mutableStateOf("") }
    var boardText by remember { mutableStateOf("") }
    var statusBanner by remember {
        mutableStateOf(str(R.string.paste_your_website_or_google_maps))
    }
    var isBusy by remember { mutableStateOf(false) }

    // Live provisioned agent state. Null means "not set up yet".
    var deployedPhone by remember { mutableStateOf<String?>(null) }
    var deployedBusiness by remember { mutableStateOf<String?>(null) }
    var defaultLanguage by remember { mutableStateOf<String?>(null) }
    var paidPlan by remember { mutableStateOf<String?>(null) }
    var catalog by remember { mutableStateOf<List<Map<String, Any>>>(emptyList()) }
    var playDetails by remember { mutableStateOf<List<ProductDetails>>(emptyList()) }

    var playingAudioAsset by remember { mutableStateOf<String?>(null) }
    var mediaPlayer by remember { mutableStateOf<MediaPlayer?>(null) }


    LaunchedEffect(Unit) {
        try {
            val w = ApiClient.onboardingApi.getMyBusiness()
            (w["assigned_did"] as? String)?.takeIf { it.isNotBlank() }?.let { deployedPhone = it }
            (w["business_name"] as? String)?.takeIf { it.isNotBlank() }?.let { deployedBusiness = it }
            (w["primary_language"] as? String)?.takeIf { it.isNotBlank() }?.let { code ->
                defaultLanguage = code
                if (pickedLanguage == null && AGENT_LANGUAGES.any { it.first == code }) selectedLanguage = code
            }
            try {
                val agent = ApiClient.onboardingApi.getMyAgent()
                (agent["business_name"] as? String)?.takeIf { it.isNotBlank() }?.let { name ->
                    deployedBusiness = name
                    statusBanner = str(R.string.saved_agent_ready, name)
                }
            } catch (_: Exception) {
                // First visit: no compiled agent yet.
            }
        } catch (e: Exception) {
            statusBanner = friendlyError(e, str(R.string.load_your_agent))
        }
    }

    var showDeleteConfirmDialog by remember { mutableStateOf(false) }
    var showReportAiDialog by remember { mutableStateOf(false) }
    var showForwardOffDialog by remember { mutableStateOf(false) }

    // Nothing is connected until the owner turns it on here.
    val connectedTools = remember { mutableStateMapOf<String, Boolean>() }

    suspend fun activatePaidPlan(productId: String, token: String) {
        val verified = ApiClient.onboardingApi.verifyPlayPurchase(
            PlayVerifyRequestDto(product_id = productId, purchase_token = token)
        )
        paidPlan = (verified["plan_id"] as? String)?.takeIf { it.isNotBlank() } ?: productId
        (verified["assigned_did"] as? String)?.takeIf { it.isNotBlank() }?.let { deployedPhone = it }
        if (deployedPhone.isNullOrBlank()) {
            try {
                val rented = ApiClient.onboardingApi.provisionNumber()
                (rented["assigned_did"] as? String)?.takeIf { it.isNotBlank() }?.let { deployedPhone = it }
            } catch (_: Exception) {
                // Payment is recorded. Number rental can be retried.
            }
        }
        statusBanner = str(R.string.plan_active, paidPlan ?: productId)
    }

    val billingHolder = remember { arrayOfNulls<PlayBilling>(1) }
    val playBilling = remember {
        PlayBilling(context) { result, purchases ->
            when (result.responseCode) {
                BillingClient.BillingResponseCode.OK -> {
                    purchases.orEmpty().forEach { purchase ->
                        val productId = purchase.paidProductId()
                        if (productId == null) {
                            if (purchase.purchaseState == com.android.billingclient.api.Purchase.PurchaseState.PENDING) {
                                statusBanner = str(R.string.play_purchase_pending)
                            }
                            return@forEach
                        }
                        scope.launch {
                            try {
                                activatePaidPlan(productId, purchase.purchaseToken)
                                billingHolder[0]?.finish(purchase)
                            } catch (e: Exception) {
                                statusBanner = friendlyError(e, str(R.string.pay_with_play))
                            }
                        }
                    }
                }
                BillingClient.BillingResponseCode.USER_CANCELED -> Unit
                else -> statusBanner = result.debugMessage.ifBlank { str(R.string.pay_with_play) }
            }
        }.also { billingHolder[0] = it }
    }

    DisposableEffect(Unit) {
        onDispose {
            mediaPlayer?.release()
            playBilling.end()
        }
    }

    LaunchedEffect(Unit) {
        try {
            val plansBody = ApiClient.onboardingApi.billingPlans()
            @Suppress("UNCHECKED_CAST")
            catalog = (plansBody["plans"] as? List<Map<String, Any>>).orEmpty()
            val me = ApiClient.onboardingApi.billingMe()
            if (me["paid"] == true) {
                paidPlan = me["plan_id"] as? String
                (me["assigned_did"] as? String)?.takeIf { it.isNotBlank() }?.let { deployedPhone = it }
            }
        } catch (_: Exception) {
            // Billing status is optional on first paint; go-live still lists fallback plans.
        }
        try {
            playDetails = playBilling.queryPlans()
        } catch (_: Exception) {
            playDetails = emptyList()
        }
        try {
            playBilling.ownedPurchases().forEach { purchase ->
                val productId = purchase.paidProductId() ?: return@forEach
                activatePaidPlan(productId, purchase.purchaseToken)
                playBilling.finish(purchase)
            }
        } catch (_: Exception) {
            // Unfinished Play purchases are retried the next time this screen opens.
        }
    }

    // Tablets and some work profiles have no dialer; that must not crash the app.
    fun openDialer(uri: String) {
        try {
            context.startActivity(Intent(Intent.ACTION_DIAL, Uri.parse(uri)))
        } catch (_: android.content.ActivityNotFoundException) {
            statusBanner = str(R.string.device_cannot_call)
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
            statusBanner = str(R.string.playing_a_sample_call, label)
        } catch (_: Exception) {
            playingAudioAsset = null
        }
    }

    fun buildFromUrl() {
        val url = targetUrl.trim().let { if (it.isNotEmpty() && !it.contains("://")) "https://$it" else it }
        if (url.isEmpty() || !android.util.Patterns.WEB_URL.matcher(url).matches()) {
            urlError = str(R.string.enter_a_link_like_yourshop_in)
            return
        }
        urlError = null
        scope.launch {
            isBusy = true
            currentPose = "scanning"
            statusBanner = str(R.string.reading_your_page_and_building_your)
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
                statusBanner = deployedPhone?.let { str(R.string.agent_for_updated_calls_use_it, biz ?: str(R.string.your_business), displayPhone(it)) }
                    ?: str(R.string.agent_ready_number_next, biz ?: str(R.string.your_business))
            } catch (e: Exception) {
                currentPose = "guidance"
                statusBanner = friendlyError(e, str(R.string.read_that_link))
            } finally {
                isBusy = false
            }
        }
    }

    fun buildFromDescription() {
        val text = description.trim()
        if (text.length < 20) {
            statusBanner = str(R.string.write_a_sentence_or_two_about)
            return
        }
        scope.launch {
            isBusy = true
            currentPose = "listening"
            statusBanner = str(R.string.building_your_agent_from_your_description)
            try {
                ApiClient.onboardingApi.ingestVoice(
                    VoiceNarrationRequestDto(
                        transcript = text,
                        language_code = selectedLanguage,
                        mascot_id = selectedMascot,
                        category_id = selectedPack,
                    )
                )
                currentPose = "celebration"
                // A business that already has its number is live; say so instead of promising setup.
                statusBanner = deployedPhone?.let { str(R.string.agent_updated_calls_use_it, displayPhone(it)) }
                    ?: str(R.string.your_agent_ready_number_next)
            } catch (e: Exception) {
                currentPose = "guidance"
                statusBanner = friendlyError(e, str(R.string.build_your_agent))
            }
            isBusy = false
        }
    }

    fun buildFromBoard() {
        val text = boardText.trim()
        if (text.length < 8) {
            statusBanner = str(R.string.paste_the_shop_board_text)
            return
        }
        scope.launch {
            isBusy = true
            currentPose = "scanning"
            statusBanner = str(R.string.building_your_agent_from_your_description)
            try {
                val res = ApiClient.onboardingApi.ingestImageOcr(
                    mapOf(
                        "extracted_text" to text,
                        "filename" to "shop_board.jpg",
                        "languages" to listOf(selectedLanguage, "en-IN").distinct(),
                        "mascot_id" to selectedMascot,
                        "category_id" to (selectedPack ?: ""),
                    )
                )
                currentPose = "celebration"
                val biz = res["business_name"]?.toString()?.takeIf { it.isNotBlank() }
                if (biz != null) deployedBusiness = biz
                statusBanner = deployedPhone?.let { str(R.string.agent_updated_calls_use_it, displayPhone(it)) }
                    ?: str(R.string.your_agent_ready_number_next)
            } catch (e: Exception) {
                currentPose = "guidance"
                statusBanner = friendlyError(e, str(R.string.build_your_agent))
            }
            isBusy = false
        }
    }

    if (showDeleteConfirmDialog) {
        AlertDialog(
            onDismissRequest = { showDeleteConfirmDialog = false },
            title = { Text(str(R.string.delete_your_account)) },
            text = {
                Text(
                    str(R.string.this_permanently_deletes_your_profile_call)
                )
            },
            confirmButton = {
                PrimaryButton(
                    onClick = {
                        showDeleteConfirmDialog = false
                        scope.launch {
                            val actorId = TokenManager.getActorId()
                            if (actorId.isNullOrBlank()) {
                                statusBanner = str(R.string.sign_in_again_before_deleting_this)
                                return@launch
                            }
                            try {
                                ApiClient.onboardingApi.deleteAccount(actorId)
                                FirebaseSession.deleteLoginAndSignOut(context)
                                onAccountDeleted()
                            } catch (e: Exception) {
                                statusBanner = friendlyError(e, str(R.string.delete_the_account))
                            }
                        }
                    },
                    colors = ButtonDefaults.buttonColors(containerColor = SangamCrimson),
                ) {
                    Text(str(R.string.delete_permanently))
                }
            },
            dismissButton = {
                SecondaryButton(onClick = { showDeleteConfirmDialog = false }) {
                    Text(str(R.string.cancel))
                }
            },
        )
    }

    if (showReportAiDialog) {
        AlertDialog(
            onDismissRequest = { showReportAiDialog = false },
            title = { Text(str(R.string.report_a_wrong_answer)) },
            text = {
                Text(str(R.string.tell_us_the_agent_quoted_a))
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
                                statusBanner = str(R.string.thanks_your_report_was_sent_for)
                            } catch (e: Exception) {
                                statusBanner = friendlyError(e, str(R.string.send_the_report))
                            }
                        }
                    },
                ) {
                    Text(str(R.string.send_report))
                }
            },
            dismissButton = {
                SecondaryButton(onClick = { showReportAiDialog = false }) {
                    Text(str(R.string.cancel))
                }
            },
        )
    }

    if (showForwardOffDialog) {
        AlertDialog(
            onDismissRequest = { showForwardOffDialog = false },
            title = { Text(str(R.string.turn_off_call_forwarding)) },
            text = {
                Text(str(R.string.your_phone_dials_002_which_turns))
            },
            confirmButton = {
                PrimaryButton(onClick = {
                    showForwardOffDialog = false
                    openDialer("tel:" + Uri.encode("##002#"))
                }) { Text(str(R.string.open_dialer)) }
            },
            dismissButton = {
                SecondaryButton(onClick = { showForwardOffDialog = false }) { Text(str(R.string.cancel)) }
            },
        )
    }

    Scaffold(
        topBar = {
            TopAppBar(
                title = { FitText(str(R.string.voice_agent)) },
                navigationIcon = { BackButton(onBack) },
                actions = {
                    IconButton(onClick = onOpenCallInbox) {
                        Icon(Icons.Default.Inbox, contentDescription = str(R.string.call_inbox))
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
                SetupSection(step = str(R.string.step_1), title = str(R.string.tell_us_about_your_business)) {
                    Text(str(R.string.your_agent_answers_in), style = MaterialTheme.typography.labelLarge, color = SangamZinc)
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
                        label = { Text(str(R.string.website_or_google_maps_link)) },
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
                        Text(str(R.string.build_my_agent_from_this_link))
                    }

                    Text(
                        str(R.string.no_website_describe_your_business_instead),
                        style = MaterialTheme.typography.bodyMedium,
                        color = SangamZinc,
                    )
                    OutlinedTextField(
                        value = description,
                        onValueChange = { description = it },
                        label = { Text(str(R.string.what_you_sell_timings_area)) },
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
                        Text(str(R.string.build_from_my_description))
                    }

                    Text(
                        str(R.string.or_paste_shop_board_text),
                        style = MaterialTheme.typography.bodyMedium,
                        color = SangamZinc,
                    )
                    OutlinedTextField(
                        value = boardText,
                        onValueChange = { boardText = it },
                        label = { Text(str(R.string.shop_board_or_menu_text)) },
                        modifier = Modifier.fillMaxWidth(),
                        minLines = 2,
                        keyboardOptions = KeyboardOptions(capitalization = KeyboardCapitalization.Sentences),
                    )
                    SecondaryButton(
                        onClick = { buildFromBoard() },
                        enabled = !isBusy,
                        modifier = Modifier
                            .fillMaxWidth()
                            .heightIn(min = 48.dp),
                    ) {
                        Text(str(R.string.build_from_shop_board))
                    }

                    Text(str(R.string.type_of_business_optional), style = MaterialTheme.typography.labelLarge, color = SangamZinc)
                    // Wraps instead of scrolling sideways: half-cut chips hid that more existed.
                    FlowRow(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        VERTICAL_PACK_CHIPS.forEach { (packId, packTitle) ->
                            FilterChip(
                                selected = selectedPack == packId,
                                onClick = { selectedPack = if (selectedPack == packId) null else packId },
                                label = { Text(str(packTitle)) },
                            )
                        }
                    }
                }
            }

            // 2. Look and voice
            item {
                SetupSection(step = str(R.string.step_2), title = str(R.string.choose_how_your_agent_looks)) {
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

                    Text(str(R.string.hear_a_sample_call), style = MaterialTheme.typography.labelLarge, color = SangamZinc)
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        listOf(
                            Triple("audio/abhishek_kn.wav", str(R.string.kannada), "ಕನ್ನಡ"),
                            Triple("audio/abhishek_ml.wav", str(R.string.malayalam), "മലയാളം"),
                            Triple("audio/abhishek_te.wav", str(R.string.telugu), "తెలుగు"),
                        ).forEach { (asset, langName, nativeLabel) ->
                            val isPlaying = playingAudioAsset == asset
                            SecondaryButton(
                                onClick = { playVoiceSample(asset, langName) },
                                modifier = Modifier.semantics {
                                    contentDescription = if (isPlaying) str(R.string.stop_sample, langName) else str(R.string.play_sample, langName)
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

            // 3. Going live: Play payment first, then Vobiz rents the number.
            item {
                SetupSection(step = str(R.string.step_3), title = str(R.string.go_live)) {
                    Text(
                        if (deployedPhone != null) str(R.string.your_business_number_is_live) else str(R.string.get_your_business_number),
                        style = MaterialTheme.typography.titleMedium,
                        fontWeight = FontWeight.SemiBold,
                    )
                    Text(
                        str(R.string.team_assigns_your_number),
                        style = MaterialTheme.typography.bodySmall,
                        color = SangamZinc,
                    )
                    paidPlan?.let { plan ->
                        Text(str(R.string.plan_active, plan), fontWeight = FontWeight.SemiBold)
                    }
                    if (deployedPhone == null) {
                        // A new payment can move the signup on, so it is read again.
                        PhoneNumberSetup(refreshKey = paidPlan) { deployedPhone = it }
                    }
                    val plans = catalog.ifEmpty {
                        STORE_PLANS.map { plan ->
                            mapOf(
                                "product_id" to plan.productId,
                                "name" to plan.productId,
                                "price_inr" to "",
                                "days" to "",
                            )
                        }
                    }
                    Text(str(R.string.choose_a_plan), style = MaterialTheme.typography.labelLarge)
                    plans.forEach { plan ->
                        val productId = plan["product_id"]?.toString().orEmpty()
                        val name = plan["name"]?.toString().orEmpty().ifBlank { productId }
                        val price = plan["price_inr"]?.toString()?.substringBefore(".") ?: ""
                        val days = plan["days"]?.toString()?.substringBefore(".") ?: ""
                        PrimaryButton(
                            onClick = {
                                val activity = context as? Activity
                                val details = playDetails.firstOrNull { it.productId == productId }
                                if (activity == null || details == null) {
                                    statusBanner = str(R.string.pay_with_play)
                                    return@PrimaryButton
                                }
                                val launched = playBilling.launch(activity, details)
                                if (launched.responseCode != BillingClient.BillingResponseCode.OK) {
                                    statusBanner = launched.debugMessage.ifBlank { str(R.string.pay_with_play) }
                                }
                            },
                            enabled = !isBusy && productId.isNotBlank(),
                            modifier = Modifier
                                .fillMaxWidth()
                                .heightIn(min = 48.dp),
                        ) {
                            Text(
                                if (price.isBlank()) name
                                else str(R.string.plan_price_line, name, price, days)
                            )
                        }
                    }
                    if (BuildConfig.DEBUG) {
                        SecondaryButton(
                            onClick = {
                                scope.launch {
                                    isBusy = true
                                    try {
                                        activatePaidPlan("vyapar", "fixture:vyapar:debug-${System.currentTimeMillis()}")
                                    } catch (e: Exception) {
                                        statusBanner = friendlyError(e, str(R.string.activate_test_plan))
                                    } finally {
                                        isBusy = false
                                    }
                                }
                            },
                            modifier = Modifier
                                .fillMaxWidth()
                                .heightIn(min = 48.dp),
                        ) {
                            Text(str(R.string.activate_test_plan))
                        }
                    }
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
                                statusBanner = str(R.string.write_to_get_your_number, SUPPORT_EMAIL)
                            }
                        },
                        modifier = Modifier
                            .fillMaxWidth()
                            .heightIn(min = 48.dp),
                    ) {
                        Text(str(R.string.email_us_to_go_live))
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
                                str(R.string.step_4_your_agent_s_number),
                                style = MaterialTheme.typography.labelLarge,
                                color = Color(0xFFD4D4D8),
                                modifier = Modifier.weight(1f),
                            )
                            Surface(color = SangamPureWhite, shape = RoundedCornerShape(4.dp)) {
                                Text(
                                    if (phone != null) str(R.string.live) else str(R.string.not_live),
                                    color = SangamObsidian,
                                    style = MaterialTheme.typography.labelSmall,
                                    fontWeight = FontWeight.Bold,
                                    maxLines = 1,
                                    modifier = Modifier.padding(horizontal = 6.dp, vertical = 2.dp),
                                )
                            }
                        }
                        Text(
                            phone?.let(::displayPhone) ?: str(R.string.no_number_yet),
                            style = MaterialTheme.typography.headlineLarge,
                            color = SangamPureWhite,
                            fontFamily = if (phone != null) FontFamily.Monospace else FontFamily.Default,
                        )
                        Text(
                            if (phone == null) {
                                str(R.string.number_appears_once_set_up)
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
                                Text(str(R.string.call_my_agent_to_test_it))
                            }
                            Text(
                                str(R.string.send_missed_calls_on_your_own),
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
                                    Text(str(R.string.turn_on_forwarding))
                                }
                                SecondaryButton(
                                    onClick = { showForwardOffDialog = true },
                                    colors = ButtonDefaults.outlinedButtonColors(contentColor = SangamPureWhite),
                                    border = BorderStroke(1.dp, Color(0xFF71717A)),
                                ) {
                                    Text(str(R.string.turn_off))
                                }
                            }
                        }
                    }
                }
            }

            // 5. Connected apps
            item {
                SetupSection(step = str(R.string.optional), title = str(R.string.connect_your_apps)) {
                    Text(
                        str(R.string.after_each_call_your_agent_can),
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
                                                statusBanner = friendlyError(e, str(R.string.connect, name))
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
                                Text(str(blurb), style = MaterialTheme.typography.bodySmall, color = SangamZinc)
                            }
                            // The whole row toggles, so the switch itself is not a separate touch target.
                            Switch(checked = enabled, onCheckedChange = null)
                        }
                    }
                }
            }

            // 7. Account and safety (Play policy: report AI output, delete account)
            item {
                SetupSection(step = str(R.string.account), title = str(R.string.safety_and_privacy)) {
                    SecondaryButton(
                        onClick = { showReportAiDialog = true },
                        modifier = Modifier
                            .fillMaxWidth()
                            .heightIn(min = 48.dp),
                    ) {
                        Icon(Icons.Default.Flag, contentDescription = null, modifier = Modifier.size(16.dp))
                        Spacer(Modifier.width(6.dp))
                        Text(str(R.string.report_a_wrong_answer))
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
                        Text(str(R.string.delete_account))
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
