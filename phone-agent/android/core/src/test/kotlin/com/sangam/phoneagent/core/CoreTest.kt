package com.sangam.phoneagent.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Test
import java.io.File
import kotlin.math.abs
import kotlin.math.sin

class CoreTest {
    private fun res(name: String) = javaClass.classLoader.getResourceAsStream(name)!!.readBytes()

    @Test
    fun featuresMatchPythonReference() {
        val f = Featurizer.fromJson(String(res("mel_filters.json")), String(res("hanning_window.json")))
        val clip = Wav.read(res("tone.wav"))
        val (feats, frames) = f.compute(Pcm.shortsToFloats(clip.samples))
        val exp = String(res("tone_expected.json"))
        assertEquals(CallBoxProtocol.field(exp, "frames")!!.toInt(), frames)
        fun row(key: String) = Featurizer.parseNumbers(exp.substringAfter("\"$key\"").substringBefore("]"))
        row("row0").forEachIndexed { i, v -> assertEquals(v, feats[0 * frames + i], 2e-3f) }
        row("row40").forEachIndexed { i, v -> assertEquals(v, feats[40 * frames + 40 + i], 2e-3f) }
        row("row79").forEachIndexed { i, v -> assertEquals(v, feats[79 * frames + frames - 10 + i], 2e-3f) }
        val meanAbs = feats.map { abs(it) }.average()
        assertEquals(CallBoxProtocol.field(exp, "meanAbs")!!.toDouble(), meanAbs, 1e-3)
    }

    @Test
    fun recognisesRealTeluguSpeech() {
        val dir = System.getProperty("phoneagent.models")?.let { File(it) }
        assumeTrue("set PHONE_AGENT_MODELS to run", dir != null && File(dir, "te/vocab.txt").exists())
        val wav = File(System.getProperty("phoneagent.sample") ?: "../../../android/app/src/main/assets/audio/abhishek_te.wav")
        assumeTrue(wav.exists())
        val clip = Wav.read(wav.readBytes())
        val pcm = Pcm.resample(Pcm.shortsToFloats(clip.samples), clip.sampleRate, 16000)
        IndicAsr(File(dir, "te")).use { asr ->
            val r = asr.transcribe(pcm)
            println("ASR ${r.audioSeconds}s audio, features ${r.featureMs} ms, model ${r.modelMs} ms: ${r.text}")
            val reference = "నమస్కారండి తప్పకుండా చెప్తాను మా బల్క్ కవాటేషన్స్ అన్ని పర్టర్న్ లెక్కన ఇస్తాం"
            assertTrue(r.text, TextMetrics.cer(reference, r.text.take(reference.length + 5)) < 0.15)
        }
    }

    @Test
    fun protocolRoundTripSkipsNoise() {
        val a = CallBoxProtocol.encode(CallBoxProtocol.EVENT, "{\"e\":\"clip\",\"number\":\"+919800000000\"}".toByteArray())
        val b = CallBoxProtocol.encode(CallBoxProtocol.AUDIO_UP, ByteArray(640) { it.toByte() })
        val bad = CallBoxProtocol.encode(CallBoxProtocol.EVENT, "x".toByteArray()).also { it[it.size - 1] = 0 }
        val noise = "ets Jun  8 2016 00:22:57\r\nrst:0x1 (POWERON_RESET)\r\n".toByteArray()
        val stream = noise + a + bad + b
        val p = CallBoxProtocol.Parser()
        val frames = stream.toList().chunked(7).flatMap { p.feed(it.toByteArray()) }
        assertEquals(2, frames.size)
        assertEquals("+919800000000", CallBoxProtocol.field(frames[0].text, "number"))
        assertEquals(640, frames[1].payload.size)
        assertEquals(1, p.badFrames)
    }

    @Test
    fun sentencesAreCutForEarlySpeech() {
        val s = SentenceSplitter()
        val pieces = "नमस्ते, रविवार को क्लिनिक बंद रहता है। आप Rs. 300 देकर सोमवार को आ सकते हैं।".chunked(5)
        val out = pieces.flatMap { s.push(it) } + listOfNotNull(s.flush())
        assertEquals(listOf("नमस्ते, रविवार को क्लिनिक बंद रहता है।", "आप Rs. 300 देकर सोमवार को आ सकते हैं।"), out)
    }

    @Test
    fun promptFormats() {
        val b = Business()
        val g4 = PromptFormat.GEMMA4.build(b.systemPrompt(Lang.HINDI), listOf(Turn("a", "b")), "c")
        assertTrue(g4.startsWith("<|turn>system\n"))
        assertTrue(g4.endsWith("<|turn>user\nc<turn|>\n<|turn>model\n"))
        val g3 = PromptFormat.GEMMA3.build("rules", emptyList(), "hello")
        assertEquals("<start_of_turn>user\nrules\n\nhello<end_of_turn>\n<start_of_turn>model\n", g3)
        assertEquals("ठीक है", PromptFormat.GEMMA4.clean("<|channel>thought\n<channel|>ठीक है<turn|>"))
    }

    @Test
    fun resampleKeepsTone() {
        val x = FloatArray(8000) { (0.5 * sin(2 * Math.PI * 300 * it / 8000.0)).toFloat() }
        val y = Pcm.resample(x, 8000, 16000)
        assertEquals(16000, y.size)
        for (i in 200 until 15800 step 97) assertEquals(0.5 * sin(2 * Math.PI * 300 * i / 16000.0), y[i].toDouble(), 0.02)
    }

    @Test
    fun detectorFindsOneUtterance() {
        val d = SpeechDetector()
        val quiet = ShortArray(16000) { ((it * 7919) % 200 - 100).toShort() }
        val loud = ShortArray(16000) { (8000 * sin(2 * Math.PI * 220 * it / 16000.0)).toInt().toShort() }
        val got = (d.push(quiet) + d.push(loud) + d.push(quiet) + d.push(quiet))
        assertEquals(1, got.size)
        assertTrue("${got[0].size}", got[0].size in 16000..26000)
    }

    @Test
    fun metrics() {
        assertEquals(0.0, TextMetrics.cer("ఆదివారం క్లినిక్", "ఆదివారం, క్లినిక్!"), 1e-9)
        assertEquals(listOf("30"), TextMetrics.inventedNumbers("ఫీజు 30 రూపాయలు, 9 నుండి", Business().facts))
    }
}
