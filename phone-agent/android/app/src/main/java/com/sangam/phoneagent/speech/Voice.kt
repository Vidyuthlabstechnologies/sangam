package com.sangam.phoneagent.speech

import android.content.Context
import android.os.Bundle
import android.speech.tts.TextToSpeech
import android.speech.tts.UtteranceProgressListener
import com.sangam.phoneagent.core.Lang
import com.sangam.phoneagent.core.Wav
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeout
import java.io.File
import java.util.Locale
import java.util.UUID
import java.util.concurrent.ConcurrentHashMap

/**
 * The speaking part: the phone's own text-to-speech engine (Google's on most
 * Indian phones), with the Telugu and Hindi voices installed for offline use.
 * Speech is written to a buffer rather than played, so the same audio can go
 * to the loudspeaker or down the phone call through the call box.
 */
class Voice(private val ctx: Context) {
    private var tts: TextToSpeech? = null
    private val pending = ConcurrentHashMap<String, CompletableDeferred<Boolean>>()
    var engineName: String = ""
        private set

    suspend fun start(): Boolean {
        val ready = CompletableDeferred<Boolean>()
        tts = TextToSpeech(ctx) { status -> ready.complete(status == TextToSpeech.SUCCESS) }
        val ok = withTimeout(15_000) { ready.await() }
        tts?.setOnUtteranceProgressListener(object : UtteranceProgressListener() {
            override fun onStart(id: String) {}
            override fun onDone(id: String) { pending.remove(id)?.complete(true) }
            @Deprecated("old API") override fun onError(id: String) { pending.remove(id)?.complete(false) }
            override fun onError(id: String, code: Int) { pending.remove(id)?.complete(false) }
        })
        engineName = tts?.defaultEngine ?: ""
        return ok
    }

    fun locale(lang: Lang) = Locale(lang.code, "IN")

    data class Status(val available: Boolean, val offline: Boolean, val voiceName: String?)

    /** Whether this language can be spoken, and without the internet. */
    fun status(lang: Lang): Status {
        val t = tts ?: return Status(false, false, null)
        val avail = t.isLanguageAvailable(locale(lang)) >= TextToSpeech.LANG_AVAILABLE
        val voices = try { t.voices?.filter { it.locale.language == lang.code } ?: emptyList() } catch (e: Exception) { emptyList() }
        val offline = voices.filter { !it.isNetworkConnectionRequired && !it.features.contains(TextToSpeech.Engine.KEY_FEATURE_NOT_INSTALLED) }
        val best = offline.minByOrNull { it.latency } ?: voices.firstOrNull()
        return Status(avail, offline.isNotEmpty(), best?.name)
    }

    data class Speech(val samples: ShortArray, val sampleRate: Int, val synthMs: Long, val by: String = "phone voice")

    /** The business owner's own voice per language, when one is imported and switched on. */
    private val owner = ConcurrentHashMap<Lang, OwnerVoice>()

    fun ownerVoice(lang: Lang): OwnerVoice? = owner[lang]

    fun setOwnerVoice(lang: Lang, voice: OwnerVoice?) {
        val old = if (voice == null) owner.remove(lang) else owner.put(lang, voice)
        if (old != null && old !== voice) old.close()
    }

    /**
     * Turns text into audio. The business speaks in the owner's voice when one
     * is loaded for the language; otherwise, and for the test caller
     * ([asBusiness] false), in the phone's installed offline voice.
     */
    suspend fun synthesize(text: String, lang: Lang, asBusiness: Boolean = true): Speech {
        if (asBusiness) owner[lang]?.let { v ->
            val r = withContext(Dispatchers.Default) { v.synthesize(text) }
            return Speech(r.samples, r.sampleRate, r.synthMs, "owner voice ${v.name}")
        }
        val t = tts ?: error("Text-to-speech not started")
        val loc = locale(lang)
        val offline = try {
            t.voices?.filter { it.locale.language == lang.code && !it.isNetworkConnectionRequired && !it.features.contains(TextToSpeech.Engine.KEY_FEATURE_NOT_INSTALLED) }
                ?.minByOrNull { it.latency }
        } catch (e: Exception) { null }
        if (offline != null) t.voice = offline else t.language = loc
        val id = UUID.randomUUID().toString()
        val out = File(ctx.cacheDir, "tts-$id.wav")
        val done = CompletableDeferred<Boolean>()
        pending[id] = done
        val t0 = System.nanoTime()
        val params = Bundle().apply { putString(TextToSpeech.Engine.KEY_PARAM_UTTERANCE_ID, id) }
        check(t.synthesizeToFile(text, params, out, id) == TextToSpeech.SUCCESS) { "Text-to-speech refused the text" }
        val ok = withTimeout(30_000) { done.await() }
        val ms = (System.nanoTime() - t0) / 1_000_000
        try {
            check(ok && out.length() > 44) { "Text-to-speech failed for ${lang.englishName}. Is the voice installed?" }
            val clip = Wav.read(out.readBytes())
            return Speech(clip.samples, clip.sampleRate, ms, "phone voice")
        } finally {
            out.delete()
        }
    }

    fun stop() {
        owner.values.forEach { it.close() }
        owner.clear()
        tts?.shutdown()
        tts = null
    }
}
