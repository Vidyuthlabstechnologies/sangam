package com.sangam.app.network

import androidx.annotation.Keep

@Keep
data class DeskSource(
    val website: String, val description: String, val language: String,
    val business_name: String = "",
)

@Keep
data class PublicAnswer(val label: String = "", val value: String = "", val source: String? = null) : java.io.Serializable

@Keep
data class DeskPreview(
    val business_name: String, val language: String, val facts: List<PublicAnswer>,
    val warnings: List<String>, val questions: List<String>,
) : java.io.Serializable

@Keep
data class DeskApproval(
    val business_name: String, val language: String, val facts: List<PublicAnswer>,
    val version: Int, val confirmed: Boolean,
)

@Keep
data class OwnerQuestion(val id: String, val question: String)

@Keep
data class Desk(
    val state: String = "new", val version: Int = 0, val agent_id: String? = null,
    val questions: List<OwnerQuestion> = emptyList(), val facts: List<PublicAnswer> = emptyList(),
    val number: String? = null, val greeting: String? = null, val business_name: String? = null,
    val language: String? = null, val verification_available: Boolean = false,
)

@Keep
data class DeskTrial(val reply: String, val needs_answer: Boolean, val desk: Desk)

@Keep
data class DeskResolution(val answer: String, val version: Int)

@Keep
data class BusinessVerification(val email: String, val kind: String, val consent: Boolean)
