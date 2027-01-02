package com.sangam.app.network

import okhttp3.MultipartBody
import okhttp3.RequestBody
import okhttp3.ResponseBody
import retrofit2.HttpException
import retrofit2.Response
import retrofit2.http.Body
import retrofit2.http.DELETE
import retrofit2.http.GET
import retrofit2.http.Multipart
import retrofit2.http.PATCH
import retrofit2.http.POST
import retrofit2.http.Part
import retrofit2.http.Path
import retrofit2.http.Query
import retrofit2.http.Streaming

/*
 * The full product on the phone: agents the business builds itself, incoming calls
 * forwarded from its existing number, call history with recordings, voices (stock and
 * cloned), Composio connectors and the subscription. Routes follow the shared contract in
 * the project files (mobile-app/api-contract.md); the backend threads own the server side.
 *
 * Gson ignores Kotlin defaults, so every list here is nullable and read through orEmpty().
 */

// ---- Agents ----------------------------------------------------------------

data class AgentDto(
    val id: String? = null,
    val name: String = "",
    val language: String = "hi",
    /** inbound, outbound or both */
    val direction: String = "inbound",
    val instructions: String = "",
    val first_line: String? = null,
    val voice_id: String? = null,
    val template: String? = null,
    val connectors: List<String>? = null,
    val transfer_number: String? = null,
    val max_call_seconds: Int? = null,
    /** draft, live or archived */
    val status: String? = null,
    val created_at: String? = null,
    val updated_at: String? = null,
    val extra_languages: List<String>? = null,
    /** Inbound opening; first_line is the outbound one. Both must say it is an AI. */
    val greeting: String? = null,
    val voice_settings: Map<String, Any?>? = null,
    /** Said word for word; the only prices and numbers the agent may say. */
    val facts: List<AgentFactDto>? = null,
    /** Longer text (FAQs, policies, menu), searched during calls. */
    val knowledge: String? = null,
    val handover_rules: String? = null,
    val record_calls: Boolean? = null,
    val version: Int? = null,
)

data class AgentFactDto(val label: String, val value: String)

data class AgentTemplateDto(
    val id: String,
    val title: String,
    val description: String?,
    val direction: String?,
    val instructions: String?,
    val outcome_fields: List<String>?,
    val suggested_connectors: List<String>?,
)

data class AgentChatTurnDto(val role: String, val text: String)
data class AgentChatRequest(val messages: List<AgentChatTurnDto>, val text: String)
data class AgentToolCallDto(val name: String, val arguments: Map<String, Any?>?, val result: Any?)
data class AgentChatReplyDto(val reply: String?, val tool_calls: List<AgentToolCallDto>?, val action: String?, val call_id: String?)

data class AgentDraftRequest(
    val description: String,
    val language: String,
    val direction: String,
    val template: String? = null,
    val business_name: String? = null,
)

data class CallMeRequest(val phone: String)
data class CallMeResponse(val call_id: String?)

// ---- Lines (incoming calls by forwarding) -----------------------------------

data class ForwardingCodesDto(
    val all: String? = null,
    val busy: String? = null,
    val no_answer: String? = null,
    val unreachable: String? = null,
    val cancel: String? = null,
)

data class LineDto(
    val id: String,
    val business_number: String,
    val forward_to_number: String?,
    val label: String?,
    val agent_id: String?,
    val enabled: Boolean = true,
    /** waiting_for_forwarding, active or error */
    val status: String?,
    val last_call_at: String?,
    val forwarding_codes: ForwardingCodesDto?,
)

data class LineCreateRequest(val business_number: String, val agent_id: String, val label: String?)
data class LineUpdateRequest(val agent_id: String? = null, val label: String? = null, val enabled: Boolean? = null)

// ---- Call history ------------------------------------------------------------

data class CallDto(
    val id: String,
    /** inbound or outbound */
    val direction: String,
    val from_number: String?,
    val to_number: String?,
    val agent_id: String?,
    val agent_name: String?,
    val started_at: String?,
    val duration_seconds: Int?,
    /** completed, no_answer, busy, failed, transferred, voicemail */
    val outcome: String?,
    val summary: String?,
    val has_recording: Boolean = false,
    val language: String?,
    /** Business result such as booked or interested, or null. */
    val result: String? = null,
)

data class CallPageDto(val items: List<CallDto>?, val next_cursor: String?)

data class CallTurnDto(val role: String, val text: String, val at_seconds: Double?)

data class CallDetailDto(
    val id: String,
    val direction: String,
    val from_number: String?,
    val to_number: String?,
    val agent_id: String?,
    val agent_name: String?,
    val started_at: String?,
    val duration_seconds: Int?,
    val outcome: String?,
    val summary: String?,
    val has_recording: Boolean = false,
    val language: String?,
    val result: String? = null,
    /** role is caller or agent */
    val transcript: List<CallTurnDto>?,
    val extracted: Map<String, Any?>?,
    val actions: List<String>?,
)

// ---- Voices -------------------------------------------------------------------

data class VoiceDto(
    val id: String,
    val name: String,
    val language: String?,
    val gender: String?,
    val description: String?,
    /** stock or cloned */
    val kind: String = "stock",
    /** ready, processing or failed */
    val status: String? = "ready",
    /** Always null from the server: play voices with POST /voices/preview. */
    val preview_url: String?,
    val speaker_name: String? = null,
    val created_at: String? = null,
)

data class ConsentScriptRequest(val language: String, val speaker_name: String)

/** The speaker reads [text] (consent and two code words), then keeps talking ([continue_text] is fine), in one take. */
data class ConsentScriptDto(
    val challenge_id: String,
    val language: String?,
    val text: String,
    val continue_text: String?,
    val expires_at: String?,
    val min_seconds: Int?,
    val max_seconds: Int?,
    val instructions: String?,
)

data class VoicePreviewRequest(val voice_id: String, val text: String, val language: String?)

// ---- Connectors ---------------------------------------------------------------

data class ConnectorDto(
    val slug: String,
    val name: String,
    val category: String?,
    val description: String?,
    val logo_url: String?,
    val connected: Boolean = false,
    /** Display string, e.g. the Google account's email. */
    val connected_account: String?,
    /** not_connected, pending, active, expired or failed */
    val status: String? = null,
    /** False in demo mode: no real app is touched. */
    val live: Boolean? = null,
    val actions: List<ConnectorActionDto>? = null,
)

/** phase: live (during the call) or after_call */
data class ConnectorActionDto(val key: String, val title: String, val phase: String?)

data class ConnectRedirectDto(val redirect_url: String?, val status: String? = null)

data class AgentActionDto(
    val key: String,
    val title: String?,
    val slug: String?,
    val phase: String?,
    val enabled: Boolean,
    val available: Boolean = true,
    val settings: Map<String, Any?>? = null,
)

data class AgentActionUpdateDto(val key: String, val enabled: Boolean, val settings: Map<String, Any?>? = null)
data class AgentActionsUpdateRequest(val actions: List<AgentActionUpdateDto>)

data class ConnectorActivityDto(val id: String, val action: String?, val status: String?, val call_id: String?, val at: String?, val summary: String?)

// ---- Subscription ---------------------------------------------------------------

data class PlanDto(
    val id: String,
    val name: String,
    val price_paise_month: Long,
    val minutes_included: Int?,
    val agents_included: Int?,
    val features: List<String>?,
    val recommended: Boolean = false,
)

data class SubscriptionDto(
    val plan_id: String?,
    val plan_name: String?,
    /** none, pending_payment, active, past_due or canceled (one l; "cancelled" also accepted) */
    val status: String,
    val renews_at: String?,
    val trial_ends_at: String?,
    val minutes_used: Int?,
    val minutes_included: Int?,
    val manage_url: String?,
)

data class CheckoutRequest(val plan_id: String)
/** checkout_url is null for a downgrade, which takes effect at the end of the period. */
data class CheckoutDto(val checkout_url: String?)

data class PlansResponseDto(val plans: List<PlanDto>?, val gst_percent: Double? = null, val currency: String? = null)

data class InvoiceDto(val id: String, val date: String?, val amount_paise: Long, val status: String?, val url: String?)

interface SangamProductApi {
    // Agents
    @GET("/agents") suspend fun agents(): List<AgentDto>
    @POST("/agents") suspend fun createAgent(@Body agent: AgentDto): AgentDto
    @POST("/agents/draft") suspend fun draftAgent(@Body body: AgentDraftRequest): AgentDto
    @GET("/agents/{id}") suspend fun agent(@Path("id") id: String): AgentDto
    @PATCH("/agents/{id}") suspend fun updateAgent(@Path("id") id: String, @Body agent: AgentDto): AgentDto
    @DELETE("/agents/{id}") suspend fun deleteAgent(@Path("id") id: String): Response<Unit>
    @POST("/agents/{id}/call-me") suspend fun callMe(@Path("id") id: String, @Body body: CallMeRequest): CallMeResponse
    @GET("/agents/templates") suspend fun agentTemplates(): List<AgentTemplateDto>
    @POST("/agents/{id}/publish") suspend fun publishAgent(@Path("id") id: String): AgentDto
    @POST("/agents/{id}/test/chat") suspend fun testChat(@Path("id") id: String, @Body body: AgentChatRequest): AgentChatReplyDto

    // Lines
    @GET("/lines") suspend fun lines(): List<LineDto>
    @POST("/lines") suspend fun createLine(@Body body: LineCreateRequest): LineDto
    @PATCH("/lines/{id}") suspend fun updateLine(@Path("id") id: String, @Body body: LineUpdateRequest): LineDto
    @DELETE("/lines/{id}") suspend fun deleteLine(@Path("id") id: String): Response<Unit>

    // Calls
    @GET("/calls") suspend fun calls(
        @Query("direction") direction: String? = null,
        @Query("agent_id") agentId: String? = null,
        @Query("cursor") cursor: String? = null,
    ): CallPageDto
    @GET("/calls/{id}") suspend fun call(@Path("id") id: String): CallDetailDto
    @Streaming @GET("/calls/{id}/recording") suspend fun recording(@Path("id") id: String): ResponseBody

    // Voices
    @GET("/voices") suspend fun voices(@Query("language") language: String? = null): List<VoiceDto>
    @POST("/voices/preview") suspend fun previewVoice(@Body body: VoicePreviewRequest): ResponseBody
    @POST("/voices/consent-script") suspend fun consentScript(@Body body: ConsentScriptRequest): ConsentScriptDto
    /** Errors: 422 consent not heard or bad recording (detail is ready to show; same script can be retried), 410 script expired. */
    @Multipart @POST("/voices/clone") suspend fun cloneVoice(
        @Part("name") name: RequestBody,
        @Part("language") language: RequestBody,
        @Part("challenge_id") challengeId: RequestBody,
        @Part("consent") consent: RequestBody,
        @Part("speaker_is_owner") speakerIsOwner: RequestBody,
        @Part audio: MultipartBody.Part,
    ): VoiceDto
    @DELETE("/voices/{id}") suspend fun deleteVoice(@Path("id") id: String): Response<Unit>

    // Connectors
    @GET("/connectors") suspend fun connectors(): List<ConnectorDto>
    @POST("/connectors/{slug}/connect") suspend fun connect(@Path("slug") slug: String): ConnectRedirectDto
    @DELETE("/connectors/{slug}") suspend fun disconnect(@Path("slug") slug: String): Response<Unit>
    /** After the browser returns: the server verifies the connection with Composio. */
    @POST("/connectors/{slug}/refresh") suspend fun refreshConnector(@Path("slug") slug: String): ConnectorDto
    /** agentId "*" is the business default. */
    @GET("/connectors/agents/{agentId}/actions") suspend fun agentActions(@Path("agentId") agentId: String): List<AgentActionDto>
    @retrofit2.http.PUT("/connectors/agents/{agentId}/actions") suspend fun setAgentActions(
        @Path("agentId") agentId: String,
        @Body body: AgentActionsUpdateRequest,
    ): List<AgentActionDto>
    @GET("/connectors/activity") suspend fun connectorActivity(@Query("limit") limit: Int = 20): List<ConnectorActivityDto>

    // Subscription
    @GET("/billing/plans") suspend fun plansPage(): PlansResponseDto
    @GET("/billing/subscription") suspend fun subscription(): SubscriptionDto
    @POST("/billing/checkout") suspend fun checkout(@Body body: CheckoutRequest): CheckoutDto
    @POST("/billing/cancel") suspend fun cancelSubscription(): SubscriptionDto
    /** A fresh checkout link for the open bill (pending_payment or past_due). */
    @POST("/billing/subscription/pay") suspend fun payOpenBill(): CheckoutDto
    @POST("/billing/subscription/resume") suspend fun resumeSubscription(): SubscriptionDto
    @GET("/billing/invoices") suspend fun invoices(): List<InvoiceDto>
}

/** True when the server does not have this feature yet (route missing), not a real failure. */
fun Throwable.isNotDeployedYet(): Boolean = this is HttpException && (code() == 404 || code() == 501)

/**
 * Agents run on our own call engine; a draft must say it is an AI assistant up front, as
 * every call must. Used by the builder to warn before saving a custom first line.
 */
fun firstLineSaysAi(line: String?): Boolean {
    if (line.isNullOrBlank()) return true
    val l = line.lowercase()
    return listOf("ai", "एआई", "artificial", "assistant", "सहायक", "सहायिका").any { l.contains(it) }
}

suspend fun SangamProductApi.plans(): List<PlanDto> = plansPage().plans.orEmpty()

/** The server spells it "canceled"; older drafts said "cancelled". */
fun SubscriptionDto.normalized(): SubscriptionDto =
    if (status == "cancelled") copy(status = "canceled") else this

/** Invoice links are paths under the API base that open without a bearer. */
fun absoluteApiUrl(url: String): String =
    if (url.startsWith("http://") || url.startsWith("https://")) url
    else TokenManager.getServerUrl().trimEnd('/') + "/" + url.trimStart('/')
