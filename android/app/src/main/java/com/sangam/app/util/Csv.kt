package com.sangam.app.util

/**
 * One spreadsheet cell, safe to open in Excel or Google Sheets.
 *
 * Caller names, notes and services come from what strangers said on a call, so
 * they are untrusted. A quote inside one would break the row, and a value that
 * starts with = + - @ (or a tab/CR) runs as a formula when the owner opens the
 * export (CSV injection). Such values get a leading apostrophe, which
 * spreadsheets show as plain text.
 */
fun csvCell(value: String): String {
    val flat = value.replace("\r\n", " ").replace('\n', ' ').replace('\r', ' ')
    val safe = if (flat.isNotEmpty() && flat[0] in "=+-@\t") "'$flat" else flat
    return "\"" + safe.replace("\"", "\"\"") + "\""
}

fun csvRow(vararg cells: String): String = cells.joinToString(",") { csvCell(it) }
