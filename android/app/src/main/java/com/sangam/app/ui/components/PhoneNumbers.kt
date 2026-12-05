package com.sangam.app.ui.components

/**
 * Turns what people actually type into E.164. Indian mobiles are usually typed as
 * "98765 43210", "098765 43210" or "+91 98765-43210"; all become "+919876543210".
 * Returns null when the text can't be a dialable number.
 */
fun normalizePhone(input: String): String? {
    val t = input.trim()
    val digits = t.filter { it.isDigit() }
    val e164 = when {
        t.startsWith("+") -> "+$digits"
        digits.length == 10 && digits[0] in '6'..'9' -> "+91$digits"
        digits.length == 11 && digits[0] == '0' && digits[1] in '6'..'9' -> "+91${digits.drop(1)}"
        digits.length == 12 && digits.startsWith("91") && digits[2] in '6'..'9' -> "+$digits"
        else -> return null
    }
    if (e164.startsWith("+91") && !Regex("^\\+91[6-9]\\d{9}$").matches(e164)) return null
    return if (Regex("^\\+[1-9]\\d{7,14}$").matches(e164)) e164 else null
}

/** "+919845012345" -> "+91 98450 12345", the way people in India write and read it. */
fun displayPhone(raw: String?): String {
    if (raw.isNullOrBlank()) return ""
    val m = Regex("^\\+91([6-9]\\d{4})(\\d{5})$").find(raw.trim()) ?: return raw
    return "+91 ${m.groupValues[1]} ${m.groupValues[2]}"
}
