package com.sangam.app.ui.components

import com.sangam.app.network.VOICE_AGENT_LANGUAGES

/**
 * The voice-agent API takes English language names ("Kannada"); people pick from names
 * in their own script. Keep the API value in state and only show the native label, so a
 * Hindi-language phone never sends "अंग्रेज़ी" to the server.
 */
private val NATIVE_NAMES = mapOf(
    "Kannada" to "ಕನ್ನಡ",
    "Hindi" to "हिन्दी",
    "English" to "English",
    "Telugu" to "తెలుగు",
    "Tamil" to "தமிழ்",
    "Malayalam" to "മലയാളം",
    "Marathi" to "मराठी",
    "Bengali" to "বাংলা",
    "Gujarati" to "ગુજરાતી",
    "Punjabi" to "ਪੰਜਾਬੀ",
    "Odia" to "ଓଡ଼ିଆ",
)

private val CODE_TO_NAME = mapOf(
    "kn" to "Kannada", "hi" to "Hindi", "en" to "English", "te" to "Telugu", "ta" to "Tamil",
    "ml" to "Malayalam", "mr" to "Marathi", "bn" to "Bengali", "gu" to "Gujarati",
    "pa" to "Punjabi", "od" to "Odia", "or" to "Odia",
)

/** "Kannada" -> "ಕನ್ನಡ (Kannada)"; English stays "English". */
fun agentLanguageLabel(apiName: String): String {
    val native = NATIVE_NAMES[apiName] ?: return apiName
    return if (native == apiName) apiName else "$native ($apiName)"
}

val AGENT_LANGUAGE_LABELS: List<String> get() = VOICE_AGENT_LANGUAGES.map(::agentLanguageLabel)

/** "kn-IN" (the business's primary language) -> "Kannada", if the agent speaks it. */
fun agentLanguageForCode(code: String?): String? =
    code?.substringBefore('-')?.lowercase()?.let(CODE_TO_NAME::get)?.takeIf { it in VOICE_AGENT_LANGUAGES }

/** "kn-IN" -> "ಕನ್ನಡ" for showing a contact's language; unknown codes are shown as given. */
fun languageNameForCode(code: String?): String {
    if (code.isNullOrBlank()) return ""
    val name = CODE_TO_NAME[code.substringBefore('-').lowercase()] ?: return code
    return NATIVE_NAMES[name] ?: name
}

/** A language as the server wrote it ("Kannada", "kn-IN" or already native) in its own script. */
fun nativeLanguageName(raw: String?): String {
    if (raw.isNullOrBlank()) return ""
    NATIVE_NAMES[raw.trim().replaceFirstChar { it.uppercase() }]?.let { return it }
    return languageNameForCode(raw)
}
