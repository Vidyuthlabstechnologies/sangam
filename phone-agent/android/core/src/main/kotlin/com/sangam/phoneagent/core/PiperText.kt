package com.sangam.phoneagent.core

import java.text.Normalizer

/**
 * Text to Piper phoneme ids, matching what piper-tts 1.9.2 does in training.
 *
 * espeak-ng (on the phone, 1.52) turns each clause into IPA. This class joins
 * the clauses into sentences the way Piper's phonemizer does, fixes the one
 * place where espeak-ng 1.52 differs from the newer espeak-ng that Piper is
 * built with (a palatal glide "ʲ" before some vowels in Telugu and Hindi),
 * merges vowel clusters and maps phonemes to model ids.
 *
 * Checked against Piper on 205 Telugu and Hindi sentences: 202 identical, the
 * other 3 differ by one glide.
 */
class PiperText(private val config: PiperConfig) {

    /** One clause from espeak-ng: its phonemes, terminator code and whether it ends a sentence. */
    data class Clause(val phonemes: String, val terminator: Int, val endOfSentence: Boolean)

    /** Clauses to sentences of phonemes (one list of phonemes per sentence). */
    fun sentences(clauses: List<Clause>): List<List<String>> {
        val out = ArrayList<List<String>>()
        val cur = StringBuilder()
        fun flush() {
            if (cur.isEmpty()) return
            val s = glide(config.espeakVoice, cur.toString())
            out.add(mergeClusters(codepoints(s)))
            cur.setLength(0)
        }
        for (c in clauses) {
            var p = LANG_SWITCH.replace(c.phonemes, "") + terminatorText(c.terminator)
            if (!c.endOfSentence) p += " "
            cur.append(Normalizer.normalize(p, Normalizer.Form.NFD))
            if (c.endOfSentence) flush()
        }
        flush()
        return out.filter { it.isNotEmpty() }
    }

    /** Phonemes to ids: BOS, PAD, then each phoneme followed by PAD, then EOS. */
    fun ids(phonemes: List<String>): LongArray {
        val m = config.phonemeIdMap
        val out = ArrayList<Long>(phonemes.size * 2 + 3)
        fun add(p: String) { m[p]?.forEach { out.add(it.toLong()) } }
        add("^"); add("_")
        for (p in phonemes) {
            if (p !in m) continue
            add(p); add("_")
        }
        add("$")
        return out.toLongArray()
    }

    private fun mergeClusters(phones: List<String>): List<String> {
        val clusters = config.vowelClusters
        if (clusters.isEmpty()) return phones
        val maxLen = clusters.maxOf { it.size }
        val out = ArrayList<String>(phones.size)
        var i = 0
        while (i < phones.size) {
            var matched = 0
            for (n in minOf(maxLen, phones.size - i) downTo 2) {
                if (phones.subList(i, i + n) in clusters) { matched = n; break }
            }
            if (matched > 0) { out.add(phones.subList(i, i + matched).joinToString("")); i += matched }
            else { out.add(phones[i]); i++ }
        }
        return out
    }

    companion object {
        private val LANG_SWITCH = Regex("\\([^)]+\\)")

        // espeak-ng translate.h clause codes, as Piper's espeakbridge maps them.
        private const val TYPE_SENTENCE = 0x00080000
        const val PERIOD = 40 or TYPE_SENTENCE
        const val QUESTION = 40 or 0x2000 or TYPE_SENTENCE
        const val EXCLAMATION = 45 or 0x3000 or TYPE_SENTENCE
        const val COMMA = 20 or 0x1000 or 0x00040000
        const val COLON = 30 or 0x00040000
        const val SEMICOLON = 30 or 0x1000 or 0x00040000

        fun terminatorText(code: Int): String = when (code and 0x000FFFFF) {
            PERIOD -> "."
            QUESTION -> "?"
            EXCLAMATION -> "!"
            COMMA -> ","
            COLON -> ":"
            SEMICOLON -> ";"
            else -> ""
        }

        fun codepoints(s: String): List<String> {
            val out = ArrayList<String>(s.length)
            var i = 0
            while (i < s.length) {
                val cp = s.codePointAt(i)
                val n = Character.charCount(cp)
                out.add(s.substring(i, i + n))
                i += n
            }
            return out
        }

        private val TE_WORD_E = Regex("(^|[ ,.?!:;])([ˈˌ]?)(e)(?!ː)")
        private val TE_AI_E = Regex("(aɪ)([ˈˌ]?)(?=e)")
        private val HI_I_VOWEL = Regex("(?<![eaoɔ])([iɪ]ː?)([ ]?[ˈˌ]?)(?=[aeiouɛʌəɪʊæɐ])")

        /** The glide newer espeak-ng inserts and 1.52 does not (Telugu and Hindi only). */
        fun glide(voice: String, s: String): String = when (voice) {
            "te" -> TE_AI_E.replace(TE_WORD_E.replace(s, "$1ʲ$2$3"), "$1ʲ$2")
            "hi" -> HI_I_VOWEL.replace(s, "$1ʲ$2")
            else -> s
        }
    }
}

/** The parts of a Piper voice's .onnx.json that synthesis needs. */
data class PiperConfig(
    val espeakVoice: String,
    val sampleRate: Int,
    val numSpeakers: Int,
    val speakerId: Int,
    val noiseScale: Float,
    val lengthScale: Float,
    val noiseW: Float,
    val phonemeIdMap: Map<String, List<Int>>,
    val vowelClusters: List<List<String>>,
    val name: String,
) {
    companion object {
        @Suppress("UNCHECKED_CAST")
        fun parse(json: String): PiperConfig {
            val root = MiniJson.parse(json) as Map<String, Any?>
            fun obj(m: Map<String, Any?>, k: String) = (m[k] as? Map<String, Any?>) ?: emptyMap()
            fun num(m: Map<String, Any?>, k: String, d: Double) = (m[k] as? Number)?.toDouble() ?: d
            val inference = obj(root, "inference")
            val idMap = obj(root, "phoneme_id_map").mapValues { (_, v) -> (v as List<Any?>).map { (it as Number).toInt() } }
            val clusters = (root["vowel_clusters"] as? List<Any?>)?.map { c -> (c as List<Any?>).map { it.toString() } } ?: emptyList()
            val speakers = obj(root, "speaker_id_map")
            val speakerId = (speakers["owner"] as? Number)?.toInt() ?: num(root, "default_speaker_id", 0.0).toInt()
            return PiperConfig(
                espeakVoice = obj(root, "espeak")["voice"]?.toString() ?: "te",
                sampleRate = num(obj(root, "audio"), "sample_rate", 22050.0).toInt(),
                numSpeakers = num(root, "num_speakers", 1.0).toInt(),
                speakerId = speakerId,
                noiseScale = num(inference, "noise_scale", 0.667).toFloat(),
                lengthScale = num(inference, "length_scale", 1.0).toFloat(),
                noiseW = num(inference, "noise_w", 0.8).toFloat(),
                phonemeIdMap = idMap,
                vowelClusters = clusters,
                name = (root["dataset"] ?: root["voice_name"] ?: "voice").toString(),
            )
        }
    }
}

/** A small JSON reader (objects, arrays, strings, numbers, true/false/null). */
object MiniJson {
    fun parse(s: String): Any? {
        val p = P(s)
        val v = p.value()
        p.ws()
        require(p.i == s.length) { "Trailing data at ${p.i}" }
        return v
    }

    private class P(val s: String) {
        var i = 0
        fun ws() { while (i < s.length && s[i].isWhitespace()) i++ }
        fun value(): Any? {
            ws()
            require(i < s.length) { "Unexpected end" }
            return when (val c = s[i]) {
                '{' -> obj()
                '[' -> arr()
                '"' -> str()
                't' -> lit("true", true)
                'f' -> lit("false", false)
                'n' -> lit("null", null)
                else -> if (c == '-' || c.isDigit()) num() else error("Bad JSON at $i: '$c'")
            }
        }
        fun lit(w: String, v: Any?): Any? { require(s.startsWith(w, i)) { "Bad literal at $i" }; i += w.length; return v }
        fun num(): Number {
            val start = i
            while (i < s.length && (s[i].isDigit() || s[i] in "+-.eE")) i++
            val t = s.substring(start, i)
            return if (t.any { it in ".eE" }) t.toDouble() else t.toLong()
        }
        fun str(): String {
            i++
            val b = StringBuilder()
            while (true) {
                val c = s[i++]
                when (c) {
                    '"' -> return b.toString()
                    '\\' -> {
                        when (val e = s[i++]) {
                            'n' -> b.append('\n'); 't' -> b.append('\t'); 'r' -> b.append('\r')
                            'b' -> b.append('\b'); 'f' -> b.append('\u000c')
                            'u' -> { b.append(s.substring(i, i + 4).toInt(16).toChar()); i += 4 }
                            else -> b.append(e)
                        }
                    }
                    else -> b.append(c)
                }
            }
        }
        fun arr(): List<Any?> {
            i++
            val out = ArrayList<Any?>()
            ws()
            if (s[i] == ']') { i++; return out }
            while (true) {
                out.add(value()); ws()
                when (s[i++]) { ',' -> continue; ']' -> return out; else -> error("Bad array at ${i - 1}") }
            }
        }
        fun obj(): Map<String, Any?> {
            i++
            val out = LinkedHashMap<String, Any?>()
            ws()
            if (s[i] == '}') { i++; return out }
            while (true) {
                ws(); val k = str(); ws()
                require(s[i++] == ':') { "Expected : at ${i - 1}" }
                out[k] = value(); ws()
                when (s[i++]) { ',' -> continue; '}' -> return out; else -> error("Bad object at ${i - 1}") }
            }
        }
    }
}
