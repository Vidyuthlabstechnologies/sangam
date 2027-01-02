package com.sangam.app.util

import android.annotation.SuppressLint
import android.content.Context
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaPlayer
import android.media.MediaRecorder
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.io.File
import java.io.RandomAccessFile
import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.sin

/*
 * Voice cloning needs a clean recording of the owner reading a passage: 16 kHz, mono,
 * 16-bit PCM in a WAV file. MediaRecorder only writes compressed formats, so this reads raw
 * samples with AudioRecord and writes the RIFF header itself (patched with the real sizes
 * when the recording stops).
 */

const val WAV_SAMPLE_RATE = 16_000
private const val BYTES_PER_SECOND = WAV_SAMPLE_RATE * 2 // mono, 16-bit
private const val HEADER_BYTES = 44

/** Writes a canonical 44-byte PCM WAV header for [dataBytes] of 16-bit mono audio. */
fun wavHeader(dataBytes: Int, sampleRate: Int = WAV_SAMPLE_RATE): ByteArray {
    val channels = 1
    val bitsPerSample = 16
    val byteRate = sampleRate * channels * bitsPerSample / 8
    val blockAlign = channels * bitsPerSample / 8
    val h = ByteArray(HEADER_BYTES)
    fun putAscii(at: Int, s: String) = s.forEachIndexed { i, c -> h[at + i] = c.code.toByte() }
    fun putInt(at: Int, v: Int) {
        h[at] = (v and 0xff).toByte()
        h[at + 1] = (v shr 8 and 0xff).toByte()
        h[at + 2] = (v shr 16 and 0xff).toByte()
        h[at + 3] = (v shr 24 and 0xff).toByte()
    }
    fun putShort(at: Int, v: Int) {
        h[at] = (v and 0xff).toByte()
        h[at + 1] = (v shr 8 and 0xff).toByte()
    }
    putAscii(0, "RIFF")
    putInt(4, 36 + dataBytes)
    putAscii(8, "WAVE")
    putAscii(12, "fmt ")
    putInt(16, 16) // PCM fmt chunk size
    putShort(20, 1) // PCM
    putShort(22, channels)
    putInt(24, sampleRate)
    putInt(28, byteRate)
    putShort(32, blockAlign)
    putShort(34, bitsPerSample)
    putAscii(36, "data")
    putInt(40, dataBytes)
    return h
}

/**
 * Records the microphone into [outFile] as a WAV. Read [level] (0..1) and [durationMs] from
 * the UI on a timer; they are updated by the recording thread. The caller must hold
 * RECORD_AUDIO before calling [start].
 */
class WavRecorder(private val outFile: File) {
    @Volatile var level: Float = 0f
        private set
    @Volatile var durationMs: Long = 0
        private set
    @Volatile var isRecording: Boolean = false
        private set

    private var record: AudioRecord? = null
    private var thread: Thread? = null

    /** Returns false when the microphone could not be opened (busy or no permission). */
    @SuppressLint("MissingPermission")
    fun start(): Boolean {
        if (isRecording) return true
        val minBuf = AudioRecord.getMinBufferSize(
            WAV_SAMPLE_RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT,
        )
        if (minBuf <= 0) return false
        val bufBytes = maxOf(minBuf, BYTES_PER_SECOND / 5)
        val rec = try {
            AudioRecord(
                MediaRecorder.AudioSource.MIC,
                WAV_SAMPLE_RATE,
                AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT,
                bufBytes * 2,
            )
        } catch (_: Exception) {
            return false
        }
        if (rec.state != AudioRecord.STATE_INITIALIZED) {
            rec.release()
            return false
        }
        try {
            rec.startRecording()
        } catch (_: Exception) {
            rec.release()
            return false
        }
        outFile.parentFile?.mkdirs()
        record = rec
        level = 0f
        durationMs = 0
        isRecording = true
        thread = Thread({ loop(rec, bufBytes / 2) }, "wav-recorder").also { it.start() }
        return true
    }

    private fun loop(rec: AudioRecord, samples: Int) {
        val buf = ShortArray(samples)
        val bytes = ByteArray(samples * 2)
        var dataBytes = 0
        RandomAccessFile(outFile, "rw").use { raf ->
            raf.setLength(0)
            raf.write(wavHeader(0))
            while (isRecording) {
                val n = rec.read(buf, 0, buf.size)
                if (n <= 0) continue
                var peak = 0
                for (i in 0 until n) {
                    val s = buf[i].toInt()
                    if (abs(s) > peak) peak = abs(s)
                    bytes[i * 2] = (s and 0xff).toByte()
                    bytes[i * 2 + 1] = (s shr 8 and 0xff).toByte()
                }
                raf.write(bytes, 0, n * 2)
                dataBytes += n * 2
                level = (peak / 32768f).coerceIn(0f, 1f)
                durationMs = dataBytes * 1000L / BYTES_PER_SECOND
            }
            raf.seek(0)
            raf.write(wavHeader(dataBytes))
        }
    }

    /** Stops and finishes the file. Returns the WAV, or null if nothing was recorded. */
    fun stop(): File? {
        if (!isRecording && record == null) return outFile.takeIf { it.exists() && it.length() > HEADER_BYTES }
        isRecording = false
        try {
            record?.stop()
        } catch (_: Exception) {
        }
        thread?.join(2_000)
        thread = null
        record?.release()
        record = null
        level = 0f
        return outFile.takeIf { it.exists() && it.length() > HEADER_BYTES }
    }
}

/**
 * Plays one clip at a time (a voice preview or the owner's own recording). Create and call
 * it on the main thread; [onDone] runs there when the clip ends, fails or is stopped.
 */
class WavPlayer(private val context: Context) {
    private var player: MediaPlayer? = null
    private var onDone: (() -> Unit)? = null

    val isPlaying: Boolean get() = player != null

    /** Writes [wav] to a temp file in cacheDir and plays it. */
    suspend fun playBytes(wav: ByteArray, onDone: () -> Unit) {
        val file = withContext(Dispatchers.IO) {
            File(context.cacheDir, "voice_preview.wav").also { it.writeBytes(wav) }
        }
        playSource(onDone) { it.setDataSource(file.absolutePath) }
    }

    fun playFile(file: File, onDone: () -> Unit) = playSource(onDone) { it.setDataSource(file.absolutePath) }

    fun playUrl(url: String, onDone: () -> Unit) = playSource(onDone) { it.setDataSource(url) }

    private fun playSource(onDone: () -> Unit, source: (MediaPlayer) -> Unit) {
        stop()
        this.onDone = onDone
        val mp = MediaPlayer()
        player = mp
        try {
            mp.setAudioAttributes(
                AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_MEDIA)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                    .build(),
            )
            source(mp)
            mp.setOnPreparedListener { it.start() }
            mp.setOnCompletionListener { stop() }
            mp.setOnErrorListener { _, _, _ -> stop(); true }
            mp.prepareAsync()
        } catch (_: Exception) {
            stop()
        }
    }

    fun stop() {
        val mp = player ?: return
        player = null
        try {
            mp.stop()
        } catch (_: Exception) {
        }
        mp.release()
        val done = onDone
        onDone = null
        done?.invoke()
    }
}

/**
 * A short soft two-note chime as WAV bytes. Stands in for a voice preview while the
 * preview route is not deployed, so the play button still does something audible.
 */
fun sampleChimeWav(seconds: Double = 0.8): ByteArray {
    val n = (WAV_SAMPLE_RATE * seconds).toInt()
    val data = ByteArray(n * 2)
    for (i in 0 until n) {
        val t = i.toDouble() / WAV_SAMPLE_RATE
        val freq = if (t < seconds / 2) 523.25 else 659.25
        val envelope = minOf(1.0, minOf(t, seconds - t) * 20)
        val s = (sin(2 * PI * freq * t) * 0.25 * envelope * Short.MAX_VALUE).toInt()
        data[i * 2] = (s and 0xff).toByte()
        data[i * 2 + 1] = (s shr 8 and 0xff).toByte()
    }
    return wavHeader(data.size) + data
}
