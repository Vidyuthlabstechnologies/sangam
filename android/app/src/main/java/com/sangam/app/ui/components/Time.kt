package com.sangam.app.ui.components

import java.time.Instant
import java.time.LocalDateTime
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.ZoneOffset
import java.time.format.DateTimeFormatter
import java.util.Locale

/**
 * Server timestamps are ISO-8601 in UTC, often without an offset ("2026-12-05T13:30:00.123456").
 * Read them as UTC and show them in the phone's time zone, so a call placed at 7 PM in
 * India reads 7 PM, not 1:30 PM. Falls back to the raw text if it can't be parsed.
 */
fun formatServerTime(raw: String?, zone: ZoneId = ZoneId.systemDefault(), locale: Locale = Locale.getDefault()): String {
    if (raw.isNullOrBlank()) return ""
    val instant = parseServerInstant(raw) ?: return raw.take(16).replace('T', ' ')
    val pattern = DateTimeFormatter.ofPattern("d MMM, h:mm a", locale)
    return pattern.format(instant.atZone(zone))
}

internal fun parseServerInstant(raw: String): Instant? {
    val s = raw.trim().replace(' ', 'T')
    return runCatching { OffsetDateTime.parse(s).toInstant() }.getOrNull()
        ?: runCatching { Instant.parse(s) }.getOrNull()
        ?: runCatching { LocalDateTime.parse(s).toInstant(ZoneOffset.UTC) }.getOrNull()
}
