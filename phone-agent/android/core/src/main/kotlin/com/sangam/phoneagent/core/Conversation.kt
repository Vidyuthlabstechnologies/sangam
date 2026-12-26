package com.sangam.phoneagent.core

/** The two languages this proof covers. Code is the speech pack folder name. */
enum class Lang(val code: String, val englishName: String, val nativeName: String) {
    TELUGU("te", "Telugu", "తెలుగు"),
    HINDI("hi", "Hindi", "हिन्दी");

    companion object {
        fun of(code: String) = entries.first { it.code == code }
    }
}

/** What the agent knows about the business. Edited in the app's Setup tab. */
data class Business(
    val name: String = "Sri Sai Eye Clinic, Kukatpally, Hyderabad",
    val facts: String = "Open Monday to Saturday, 9 am to 8 pm. Closed on Sunday. " +
        "Doctor: Dr. Ramesh. Consultation fee: Rs 300. Eye test and spectacles available. " +
        "Appointments: take the caller's name and preferred day and time; the team confirms by SMS.",
    val greetingTe: String = "నమస్కారం, శ్రీ సాయి ఐ క్లినిక్. నేను మీకు ఎలా సహాయం చేయగలను?",
    val greetingHi: String = "नमस्ते, श्री साई आई क्लिनिक। मैं आपकी क्या मदद कर सकती हूँ?",
) {
    fun greeting(lang: Lang) = if (lang == Lang.TELUGU) greetingTe else greetingHi

    fun systemPrompt(lang: Lang): String =
        "You are the phone receptionist for $name. You are talking on a phone call.\n" +
            "Facts: $facts\n" +
            "Rules: Reply only in ${lang.englishName}, written in ${lang.englishName} script. " +
            "Use one or two short spoken sentences. Say prices and times exactly as in the facts, as digits. " +
            "If you do not know something, say the team will call back. No lists, no emojis, no English unless the caller uses it."
}

data class Turn(val user: String, val agent: String)

/** Chat formats for the on-phone models. Each model needs its own turn markers. */
enum class PromptFormat {
    GEMMA3, GEMMA4;

    fun build(system: String, history: List<Turn>, user: String): String {
        val sb = StringBuilder()
        when (this) {
            GEMMA4 -> {
                sb.append("<|turn>system\n").append(system.trim()).append("<turn|>\n")
                for (t in history) {
                    sb.append("<|turn>user\n").append(t.user.trim()).append("<turn|>\n")
                    sb.append("<|turn>model\n").append(t.agent.trim()).append("<turn|>\n")
                }
                sb.append("<|turn>user\n").append(user.trim()).append("<turn|>\n<|turn>model\n")
            }
            GEMMA3 -> {
                // Gemma 3 has no system role: the rules go at the top of the first user turn.
                var first = true
                fun userTurn(text: String) {
                    sb.append("<start_of_turn>user\n")
                    if (first) { sb.append(system.trim()).append("\n\n"); first = false }
                    sb.append(text.trim()).append("<end_of_turn>\n")
                }
                for (t in history) {
                    userTurn(t.user)
                    sb.append("<start_of_turn>model\n").append(t.agent.trim()).append("<end_of_turn>\n")
                }
                userTurn(user)
                sb.append("<start_of_turn>model\n")
            }
        }
        return sb.toString()
    }

    /** Removes markers a model sometimes prints as text (for example an empty thought channel). */
    fun clean(text: String): String {
        var s = text
        val channelEnd = s.indexOf("<channel|>")
        if (s.trimStart().startsWith("<|channel>") && channelEnd >= 0) s = s.substring(channelEnd + "<channel|>".length)
        for (m in listOf("<turn|>", "<|turn>", "<end_of_turn>", "<start_of_turn>", "<eos>", "<|channel>", "<channel|>")) s = s.replace(m, "")
        return s.replace(Regex("[*#_`]"), "").trim()
    }
}

/**
 * Cuts streamed model text into sentences so the first one can be spoken while
 * the rest is still being written. Telugu and English end with . ? !, Hindi with the danda.
 */
class SentenceSplitter(private val minChars: Int = 12) {
    private val buf = StringBuilder()

    fun push(piece: String): List<String> {
        buf.append(piece)
        val out = ArrayList<String>()
        while (true) {
            var cut = -1
            for (i in buf.indices) {
                val c = buf[i]
                if ((c == '.' || c == '?' || c == '!' || c == '।' || c == '\n') && i + 1 >= minChars) {
                    // "Rs." / "Dr." / "9.30" are not sentence ends.
                    val next = if (i + 1 < buf.length) buf[i + 1] else ' '
                    if (c == '.' && (next.isDigit() || isAbbreviation(i))) continue
                    if (i + 1 == buf.length && c == '.') continue // wait: might be "Rs." mid-sentence
                    cut = i + 1
                    break
                }
            }
            if (cut < 0) break
            val s = buf.substring(0, cut).trim()
            buf.delete(0, cut)
            if (s.isNotEmpty()) out.add(s)
        }
        return out
    }

    fun flush(): String? {
        val s = buf.toString().trim()
        buf.setLength(0)
        return s.ifEmpty { null }
    }

    private fun isAbbreviation(dot: Int): Boolean {
        val start = maxOf(0, dot - 3)
        val word = buf.substring(start, dot).takeLastWhile { it.isLetter() }
        return word.lowercase() in setOf("rs", "dr", "mr", "mrs", "ms", "no", "st")
    }
}

object TextMetrics {
    /** Character error rate after dropping spaces and punctuation, 0.0 = perfect. */
    fun cer(reference: String, hypothesis: String): Double {
        val r = normalise(reference)
        val h = normalise(hypothesis)
        if (r.isEmpty()) return if (h.isEmpty()) 0.0 else 1.0
        var prev = IntArray(h.length + 1) { it }
        var cur = IntArray(h.length + 1)
        for (i in 1..r.length) {
            cur[0] = i
            for (j in 1..h.length) {
                val cost = if (r[i - 1] == h[j - 1]) 0 else 1
                cur[j] = minOf(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            }
            val t = prev; prev = cur; cur = t
        }
        return prev[h.length].toDouble() / r.length
    }

    private fun normalise(s: String) = s.filter { it.isLetterOrDigit() || Character.getType(it) == Character.NON_SPACING_MARK.toInt() || Character.getType(it) == Character.COMBINING_SPACING_MARK.toInt() }

    /** Numbers the agent said that are not in the business facts: a sign it made something up. */
    fun inventedNumbers(reply: String, facts: String): List<String> {
        val known = Regex("\\d+").findAll(facts).map { it.value }.toSet()
        return Regex("\\d+").findAll(reply).map { it.value }.filter { it !in known }.toList()
    }
}

/** Fixed caller questions for the benchmark, so runs on different phones compare. */
object TestScript {
    val questions: Map<Lang, List<String>> = mapOf(
        Lang.TELUGU to listOf(
            "నమస్కారం, ఆదివారం క్లినిక్ తెరిచి ఉంటుందా?",
            "డాక్టర్ గారిని చూడటానికి ఫీజు ఎంత?",
            "రేపు సాయంత్రం ఆరు గంటలకు అపాయింట్‌మెంట్ కావాలి.",
            "మీ క్లినిక్ ఎన్ని గంటలకు మూసేస్తారు?",
            "నా పేరు సురేష్, కళ్ళ పరీక్ష చేయించుకోవాలి.",
        ),
        Lang.HINDI to listOf(
            "नमस्ते, क्या रविवार को क्लिनिक खुला है?",
            "डॉक्टर से मिलने की फीस कितनी है?",
            "मुझे कल शाम छह बजे का अपॉइंटमेंट चाहिए।",
            "आपका क्लिनिक कितने बजे बंद होता है?",
            "मेरा नाम सुरेश है, मुझे आँखों की जाँच करानी है।",
        ),
    )
}
