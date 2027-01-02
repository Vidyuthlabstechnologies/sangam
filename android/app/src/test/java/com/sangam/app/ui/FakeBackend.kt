package com.sangam.app.ui

import android.content.Context
import com.sangam.app.network.TokenManager
import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.RecordedRequest

/**
 * Serves realistic sample data so screenshots show filled screens, not just error states.
 * Points the app at it through TokenManager's saved server URL.
 */
object FakeBackend {
    private var server: MockWebServer? = null

    fun start(context: Context) {
        if (server != null) return
        val s = MockWebServer()
        s.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                val path = request.path.orEmpty().substringBefore('?')
                val body = route(request.method.orEmpty(), path) ?: return MockResponse().setResponseCode(404)
                return MockResponse().setHeader("Content-Type", "application/json").setBody(body)
            }
        }
        s.start()
        server = s
        // TokenManager normally uses EncryptedSharedPreferences, which needs the Android keystore.
        val prefs = context.getSharedPreferences("screenshot_prefs", Context.MODE_PRIVATE)
        TokenManager::class.java.getDeclaredField("prefs").apply { isAccessible = true }.set(TokenManager, prefs)
        TokenManager.saveServerUrl(s.url("/").toString())
    }

    private const val WF1 = """{"id":"wf1","name":"Approve site visit for Ramesh Traders","description":"Caller asked for a factory visit on Monday","initiator_id":"a1","current_phase":"APPROVAL","state":"active","phases":["INITIATION","APPROVAL","EXECUTION"],"created_at":"2026-11-14T10:00:00Z","updated_at":"2026-11-14T10:00:00Z","approvals":[{"id":"ap1","workflow_id":"wf1","status":"pending","required_actors":["a1"]}]}"""
    private const val WF2 = """{"id":"wf2","name":"Send quotation for 20 tonnes of quartz powder","description":null,"initiator_id":"a1","current_phase":"EXECUTION","state":"draft","phases":["INITIATION","EXECUTION"],"created_at":"2026-11-13T10:00:00Z","updated_at":"2026-11-13T10:00:00Z","approvals":[],"handoffs":[],"exceptions":[]}"""
    private const val WF3 = """{"id":"wf3","name":"Follow up on missed call from Dr. Priya's clinic","description":null,"initiator_id":"a1","current_phase":"SETTLEMENT","state":"completed","phases":["INITIATION","SETTLEMENT"],"created_at":"2026-11-12T10:00:00Z","updated_at":"2026-11-12T10:00:00Z","approvals":[],"handoffs":[],"exceptions":[]}"""

    private fun route(method: String, path: String): String? = when {
        path == "/workflows" -> """{"items":[$WF1,$WF2,$WF3],"total":3,"page":1,"page_size":10}"""
        path.startsWith("/workflows/") -> WF1
        path == "/actors" -> """[
            {"id":"a1","type":"human","name":"Varshini","email":"owner@example.in","roles":["owner"],"is_active":true},
            {"id":"a2","type":"ai_agent","name":"Kite reception agent","email":null,"roles":["agent"],"is_active":true},
            {"id":"a3","type":"human","name":"Suresh (accounts)","email":"accounts@example.in","roles":["approver"],"is_active":false}]"""
        path == "/vendors" -> """[
            {"id":"v1","name":"Sri Lakshmi Pharma Distributors","legal_name":null,"gstin":"29ABCDE1234F1Z5","address":"Bengaluru","status":"qualified","created_at":"2026-11-01T00:00:00Z","qualification_workflow_id":null,
             "licences":[{"id":"l1","licence_type":"Form 20B","licence_number":"KA-B12-345","issuing_authority":"Drugs Control, Karnataka","issue_date":"2022-01-01","expiry_date":"2026-12-01","verified":true,"extraction_confidence":0.97,"is_expired":false,"days_until_expiry":17}],"has_expired_licence":false,"is_qualifiable":true},
            {"id":"v2","name":"Mahalaxmi Medicals","legal_name":null,"gstin":null,"address":null,"status":"draft","created_at":"2026-11-02T00:00:00Z","qualification_workflow_id":null,"licences":[],"has_expired_licence":false,"is_qualifiable":false}]"""
        path.startsWith("/vendors/") -> """{"id":"v1","name":"Sri Lakshmi Pharma Distributors","legal_name":"Sri Lakshmi Pharma Distributors Pvt Ltd","gstin":"29ABCDE1234F1Z5","address":"12 Chickpet, Bengaluru 560053","status":"qualified","created_at":"2026-11-01T00:00:00Z","qualification_workflow_id":null,
             "licences":[{"id":"l1","licence_type":"Form 20B","licence_number":"KA-B12-345","issuing_authority":"Drugs Control, Karnataka","issue_date":"2022-01-01","expiry_date":"2026-12-01","verified":true,"extraction_confidence":0.97,"is_expired":false,"days_until_expiry":17}],"has_expired_licence":false,"is_qualifiable":true}"""
        path == "/receptionist/preview" && method == "POST" ->
            """{"business_name":"Test Clinic","language":"en","facts":[{"label":"Services","value":"Dental care"}],"warnings":[],"questions":[]}"""
        path == "/receptionist" -> """{"state":"new","version":0}"""
        path == "/onboarding/business/me" -> """{"tenant_id":"t1","status":"ACTIVE","assigned_did":"+918041234567","business_name":"Ramesh Traders","gstin":"29ABCDE1234F1Z5","primary_language":"kn-IN","dlt_entity_id":null,"caller_id":null,"plan_id":"starter","plan_status":"active","total_minutes_consumed":124.5,"retention_days":90}"""
        path == "/onboarding/agent/me" -> """{"business_name":"Ramesh Traders","greeting":"Namaskara, Ramesh Traders.","status":"READY"}"""
        path == "/onboarding/phone" -> """{"status":"ready","number":"+918041234567","failed_documents":[]}"""
        path == "/billing/plans" -> """{"charge_first":true,"stores":["play","apple"],"plans":[{"product_id":"vyapar","name":"Vyapar Starter","days":30,"price_inr":2499,"kind":"subscription"}]}"""
        path == "/billing/me" -> """{"tenant_id":"t1","plan_id":"vyapar","plan_valid_until":"2027-02-01T00:00:00","assigned_did":"+918041234567","paid":true}"""
        path == "/campaigns/do-not-call" -> """[{"id":"d1","phone":"+919845055555","reason":"opted_out","created_at":"2026-12-04T09:15:00"},{"id":"d2","phone":"+919845066666","reason":"manual","created_at":"2026-12-03T13:40:00"}]"""
        path == "/onboarding/plans" -> null
        path == "/agent-callbacks" -> """[
            {"id":"c1","caller_name":"Anil Kumar","caller_phone":"+919845012345","service":"Quartz powder quote","language":"Kannada","urgency":"urgent","notes":"Needs 20 tonnes delivered to Hosur by Friday. Asked for best price per tonne.","preferred_time":"Today 4-6 PM","status":"new"},
            {"id":"c2","caller_name":"Fatima Begum","caller_phone":"+919900112233","service":"Appointment","language":"Hindi","urgency":"normal","notes":"Wants a Saturday morning slot for her son.","preferred_time":"","status":"contacted"}]"""
        path == "/voice-agents/agents" -> """[{"id":"va1","tenant_id":"t1","app_id":"app1","app_version":3,"label":"Reception (Kannada)","agent_phone_number":"+918041234567","can_call_out":true},
            {"id":"va2","tenant_id":"t1","app_id":"app2","app_version":1,"label":"Sales follow-up","agent_phone_number":null,"can_call_out":false}]"""
        path == "/voice-agents/calls" -> """[{"id":"call1","attempt_id":"at1","app_id":"app1","user_phone":"+919845012345","status":"completed","duration_seconds":143.0,"failure_reason":null,"created_at":"2026-11-14T09:30:00Z"},
            {"id":"call2","attempt_id":"at2","app_id":"app1","user_phone":"+919900112233","status":"failed","duration_seconds":null,"failure_reason":"No answer","created_at":"2026-11-14T08:10:00Z"}]"""
        path == "/campaigns" -> """[{"id":"cp1","name":"Villa plots, Outer Ring Road","mode":"simulation","app_id":null,"goal":"Site visit booked","target_count":50,"language":"kn-IN","pitch":"Outer Ring Road villa plots","business_name":"Sri Sai Developers","concurrency":100,"window_start_hour":9,"window_end_hour":21,"status":"running","hold_reason":null,"success_count":18,"contacts_total":300,"counts":{"pending":118,"dialing":4,"connected":60,"no_answer":82,"busy":20,"failed":12,"suppressed":4},"started_at":"2026-12-05T10:00:00","finished_at":null,"created_at":"2026-12-05T09:58:00"},{"id":"cp2","name":"Diwali offer follow-up","mode":"live","app_id":"app1","goal":"Order confirmed","target_count":20,"language":"hi-IN","pitch":null,"business_name":"Ramesh Traders","concurrency":5,"window_start_hour":9,"window_end_hour":21,"status":"running","hold_reason":"outside_calling_window","success_count":0,"contacts_total":40,"counts":{"pending":40},"started_at":null,"finished_at":null,"created_at":"2026-12-04T22:00:00"}]"""
        path == "/campaigns/cp1/live" -> """{"campaign":{"id":"cp1","name":"Villa plots, Outer Ring Road","mode":"simulation","app_id":null,"goal":"Site visit booked","target_count":50,"language":"kn-IN","pitch":"Outer Ring Road villa plots","business_name":"Sri Sai Developers","concurrency":100,"window_start_hour":9,"window_end_hour":21,"status":"running","hold_reason":null,"success_count":18,"contacts_total":300,"counts":{"pending":118,"dialing":4,"connected":60,"no_answer":82,"busy":20,"failed":12,"suppressed":4},"started_at":"2026-12-05T10:00:00","finished_at":null,"created_at":"2026-12-05T09:58:00"},"progress":0.36,
            "active":[{"id":"k1","name":"Manjunath R","phone":"+919845011111","language":"kn-IN","phase":"in_call","elapsed_seconds":48,"line":{"role":"user","content":"Saturday morning is fine, send me the location"}},
                      {"id":"k2","name":"Lakshmi Devi","phone":"+919845022222","language":"kn-IN","phase":"ringing","elapsed_seconds":6,"line":null}],
            "recent":[{"id":"k3","name":"Prakash Hegde","phone":"+919845033333","language":"kn-IN","status":"connected","attempts":1,"succeeded":true,"opted_out":false,"summary":"Booked a site visit for Sunday 11 AM","duration_seconds":122.0,"completed_at":"2026-12-05T10:12:00"},
                      {"id":"k4","name":"Asha K","phone":"+919845044444","language":"kn-IN","status":"no_answer","attempts":1,"succeeded":false,"opted_out":false,"summary":"Not interested right now","duration_seconds":35.0,"completed_at":"2026-12-05T10:11:00"}],
            "versus_telecaller":{"calls_finished":178,"ai_elapsed_seconds":720,"one_telecaller_seconds":32040,"telecallers_to_match":44,"assumptions":"One telecaller dials one number at a time: talk time (or 30 s ringing) plus 60 s to dial and take notes per call."},"simulated":true}"""
        else -> null
    }
}
