package com.sangam.app.ui.components

/** "+919845012345" -> "+91 98450 12345", the way people in India write and read it. */
fun displayPhone(raw: String?): String {
    if (raw.isNullOrBlank()) return ""
    val m = Regex("^\\+91([6-9]\\d{4})(\\d{5})$").find(raw.trim()) ?: return raw
    return "+91 ${m.groupValues[1]} ${m.groupValues[2]}"
}
