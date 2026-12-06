package com.sangam.app.network

/**
 * Turn what an Indian user types into an E.164 number, or null if it cannot be one.
 *
 * People type 98765 43210, 098765 43210, 91 98765 43210 or +91 98765 43210, and
 * often keep the "+91" the field starts with in front of a number that already
 * has its trunk 0 or country code. All of those mean the same mobile, so they are
 * folded to +919876543210 instead of dialling a wrong (or premium) number.
 */
object PhoneNumbers {
    private val E164 = Regex("^\\+[1-9]\\d{7,14}$")

    fun toE164(raw: String): String? {
        val trimmed = raw.trim()
        val hasPlus = trimmed.startsWith("+")
        var digits = trimmed.filter(Char::isDigit)
        if (digits.isEmpty()) return null
        if (hasPlus && !digits.startsWith("91")) {
            // Another country's number, typed in full.
            return "+$digits".takeIf { E164.matches(it) }
        }
        if (hasPlus) digits = digits.removePrefix("91")
        // Indian national forms: strip the trunk 0 and a repeated country code.
        digits = digits.trimStart('0')
        if (digits.length == 12 && digits.startsWith("91")) digits = digits.substring(2)
        // A 10-digit Indian number; mobiles start 6-9, landlines with an STD code 2-5.
        if (digits.length != 10 || digits[0] !in '2'..'9') return null
        return "+91$digits"
    }
}
