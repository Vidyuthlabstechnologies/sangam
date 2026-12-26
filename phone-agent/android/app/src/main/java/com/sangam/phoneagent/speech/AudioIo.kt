package com.sangam.phoneagent.speech

import android.annotation.SuppressLint
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.AudioTrack
import android.media.MediaRecorder
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

/** Phone microphone at 16 kHz with the system echo canceller (voice call tuning). */
class Mic {
    private var job: Job? = null
    private var rec: AudioRecord? = null

    @SuppressLint("MissingPermission")
    fun start(scope: CoroutineScope, onSamples: (ShortArray) -> Unit) {
        val rate = 16000
        val min = AudioRecord.getMinBufferSize(rate, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
        val r = AudioRecord(MediaRecorder.AudioSource.VOICE_COMMUNICATION, rate, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT, maxOf(min, 6400))
        check(r.state == AudioRecord.STATE_INITIALIZED) { "Microphone not available" }
        rec = r
        r.startRecording()
        job = scope.launch(Dispatchers.IO) {
            val buf = ShortArray(320)
            while (isActive) {
                val n = r.read(buf, 0, buf.size)
                if (n > 0) onSamples(buf.copyOf(n))
            }
        }
    }

    fun stop() {
        job?.cancel()
        rec?.run { try { stop() } catch (_: Exception) {}; release() }
        rec = null
    }
}

/** Plays agent speech on the loudspeaker (used when talking to the agent without a call). */
class Player {
    fun play(samples: ShortArray, rate: Int) {
        val track = AudioTrack.Builder()
            .setAudioAttributes(AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA).setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build())
            .setAudioFormat(AudioFormat.Builder().setSampleRate(rate).setChannelMask(AudioFormat.CHANNEL_OUT_MONO).setEncoding(AudioFormat.ENCODING_PCM_16BIT).build())
            .setTransferMode(AudioTrack.MODE_STATIC)
            .setBufferSizeInBytes(maxOf(samples.size * 2, 4096))
            .build()
        try {
            track.write(samples, 0, samples.size)
            track.play()
            Thread.sleep(samples.size * 1000L / rate + 120)
        } finally {
            track.release()
        }
    }
}
