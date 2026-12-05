package com.sangam.app.util

import java.time.LocalDateTime
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.ZoneOffset
import java.time.format.DateTimeFormatter
import java.util.Locale

/**
 * The backend stores times in UTC, usually without an offset
 * ("2026-12-05T19:34:10.470449"). Showing that text as-is put an evening call
 * at 19:34 when it was 01:04 at night in India. This reads it as UTC and shows
 * it in the phone's own time zone, like "6 Dec, 1:04 am".
 */
object ServerTime {
    // Month names follow the app's language ("14 नव॰"); default locale tracks the in-app picker.
    fun label(iso: String?, zone: ZoneId = ZoneId.systemDefault(), locale: Locale = Locale.getDefault()): String {
        if (iso.isNullOrBlank()) return ""
        val instant = try {
            OffsetDateTime.parse(iso).toInstant()
        } catch (_: Exception) {
            try {
                LocalDateTime.parse(iso).toInstant(ZoneOffset.UTC)
            } catch (_: Exception) {
                return iso.take(16).replace('T', ' ')
            }
        }
        val text = DateTimeFormatter.ofPattern("d MMM, h:mm a", locale).format(instant.atZone(zone))
        return if (locale.language == "en") text.replace("AM", "am").replace("PM", "pm") else text
    }
}
