package com.sangam.app.network

import okhttp3.ResponseBody
import retrofit2.http.Body
import retrofit2.http.DELETE
import retrofit2.http.GET
import retrofit2.http.PATCH
import retrofit2.http.POST
import retrofit2.http.Path
import retrofit2.http.Streaming

// ---- REST: business profile, do-not-call list, campaign export -------------
// India calling rules: TRAI (DLT id, 140/1600 caller id, opt-outs) and DPDP
// (retention, erasure). See backend/app/core/compliance.py.

data class BusinessProfileDto(
    val tenant_id: String,
    val business_name: String,
    val gstin: String?,
    val primary_language: String?,
    val dlt_entity_id: String?,
    val caller_id: String?,
    val retention_days: Int?,
    val assigned_did: String?,
    val plan_id: String? = null,
    val plan_status: String? = null,
    val total_minutes_consumed: Double? = null,
)

/** Only non-null fields are sent, so a blank box does not clear a saved value by accident. */
data class BusinessProfileUpdate(
    val business_name: String? = null,
    val gstin: String? = null,
    val dlt_entity_id: String? = null,
    val caller_id: String? = null,
    val retention_days: Int? = null,
)

data class DoNotCallDto(
    val id: String,
    val phone: String,
    val reason: String,
    val created_at: String,
)

data class DoNotCallRequest(val phone: String, val erase: Boolean)

data class DoNotCallResult(val phone: String, val blocked: Boolean, val calls_erased: Int)

interface SangamBusinessApi {
    @GET("/onboarding/business/me")
    suspend fun myBusiness(): BusinessProfileDto

    @PATCH("/onboarding/business/me")
    suspend fun updateBusiness(@Body body: BusinessProfileUpdate): BusinessProfileDto

    @GET("/campaigns/do-not-call")
    suspend fun doNotCall(): List<DoNotCallDto>

    @POST("/campaigns/do-not-call")
    suspend fun addDoNotCall(@Body body: DoNotCallRequest): DoNotCallResult

    @DELETE("/campaigns/do-not-call/{id}")
    suspend fun removeDoNotCall(@Path("id") id: String): retrofit2.Response<Unit>

    @Streaming
    @GET("/campaigns/{id}/export.csv")
    suspend fun exportCampaign(@Path("id") campaignId: String): ResponseBody
}
