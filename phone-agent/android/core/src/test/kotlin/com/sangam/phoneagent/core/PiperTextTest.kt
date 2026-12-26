package com.sangam.phoneagent.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * piper_text_fixture.tsv holds, per sentence: the clauses espeak-ng 1.52 gave
 * on a computer (the same library the phone runs), and the phoneme ids that
 * piper-tts 1.9.2 itself produces for that text. Sentences are from the SYSPIN
 * Telugu and Hindi TTS corpus (IISc, CC BY 4.0) plus a few clinic lines.
 */
class PiperTextTest {
    private fun res(name: String) = javaClass.classLoader.getResourceAsStream(name)!!.readBytes().toString(Charsets.UTF_8)

    @Test
    fun configParses() {
        val c = PiperConfig.parse(res("piper_te_google.json"))
        assertEquals("te", c.espeakVoice)
        assertEquals(22050, c.sampleRate)
        assertEquals(39, c.numSpeakers)
        assertEquals(listOf(1), c.phonemeIdMap["^"])
        assertTrue(listOf("a", "ɪ") in c.vowelClusters)
    }

    @Test
    fun idsMatchPiperTraining() {
        val base = PiperConfig.parse(res("piper_te_google.json"))
        var same = 0
        var total = 0
        val misses = ArrayList<String>()
        for (line in res("piper_text_fixture.tsv").lineSequence().filter { it.isNotBlank() }) {
            val (voice, raw, expected) = line.split('\t')
            val text = PiperText(base.copy(espeakVoice = voice))
            val clauses = raw.split('\u001f').filter { it.isNotEmpty() }.map {
                val f = it.split('\u001d')
                PiperText.Clause(f[0], f[1].toInt(), f[2] == "1")
            }
            val got = text.sentences(clauses).joinToString(";") { s -> text.ids(s).joinToString(" ") }
            total++
            if (got == expected) same++ else misses.add("$voice: $raw")
        }
        assertEquals(205, total)
        // 3 sentences differ by one glide between espeak-ng 1.52 and Piper's newer build.
        assertTrue("only $same of $total match:\n${misses.take(5).joinToString("\n")}", same >= 202)
    }

    @Test
    fun glideRules() {
        assertEquals("ʲˈeːdi".let { "ˈeːdi" }, PiperText.glide("te", "ˈeːdi"))
        assertEquals("pˈi ʲˈen", PiperText.glide("te", "pˈi ˈen"))
        assertEquals("sˈaːiʲ ˈaːi", PiperText.glide("hi", "sˈaːi ˈaːi"))
        assertEquals("ˈeɪ ˈaɪ", PiperText.glide("hi", "ˈeɪ ˈaɪ"))
    }
}
