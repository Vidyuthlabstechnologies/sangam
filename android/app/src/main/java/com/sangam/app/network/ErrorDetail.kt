package com.sangam.app.network

import org.json.JSONObject
import retrofit2.HttpException

/**
 * The backend's human-readable reason for a refused request (FastAPI's
 * `{"detail": "..."}`), such as "Calls go out only between 9 AM and 9 PM IST".
 * Null for validation lists, HTML error pages and anything long, so a screen
 * never shows a stack trace or raw JSON. Reads the error body, which OkHttp
 * lets you read once, so call it at most once per exception.
 */
fun HttpException.serverDetail(): String? = try {
    val body = response()?.errorBody()?.string().orEmpty()
    val detail = JSONObject(body).opt("detail")
    (detail as? String)?.trim()?.takeIf { it.isNotEmpty() && it.length <= 200 && !it.contains('\n') }
} catch (_: Exception) {
    null
}
