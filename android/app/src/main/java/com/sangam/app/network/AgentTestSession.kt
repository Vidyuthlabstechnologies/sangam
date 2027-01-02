package com.sangam.app.network

import android.annotation.SuppressLint
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.AudioTrack
import android.media.MediaRecorder
import android.media.audiofx.AcousticEchoCanceler
import android.media.audiofx.NoiseSuppressor
import com.sangam.app.R
import com.sangam.app.ui.components.str
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString
import okio.ByteString.Companion.toByteString
import org.json.JSONObject
import java.util.concurrent.TimeUnit

/**
 * Where the in-app voice test lives. The test runs the real call pipeline, so the call
 * engine serves it, and its public URL is not settled yet. Until the build carries a
 * CALL_ENGINE_URL, the test goes to the API host (which can proxy it). Change only this.
 */
fun agentTestBaseUrl(): String =
    com.sangam.app.BuildConfig.CALL_ENGINE_URL.ifBlank { TokenManager.getServerUrl() }

data class AgentTestLine(val role: String, val text: String)

sealed class AgentTestState {
    data object Idle : AgentTestState()
    data object Connecting : AgentTestState()
    data object Live : AgentTestState()
    data object Ended : AgentTestState()
    /** [notReady]: the server has no voice test yet (404/501/503), so typing is the way to test. */
    data class Failed(val message: String, val notReady: Boolean = false) : AgentTestState()
}

/**
 * One live voice test of a builder agent over `WS /agents/{id}/test`.
 *
 * Modelled on [VoiceAgentSession]: we stream 16 kHz mono PCM16 from the mic as binary
 * frames and play the agent's PCM16 (16 kHz unless the server announces another rate in an
 * "audio_format" message). Text frames are {"type":"transcript","role":"user|agent","text"}
 * and {"type":"end"}. The screen asks for RECORD_AUDIO before [start].
 */
class AgentTestSession(private val agentId: String) {

    private val scope = CoroutineScope(Dispatchers.IO + SupervisorJob())
    private val client = OkHttpClient.Builder()
        .pingInterval(20, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.SECONDS)
        .build()

    private val _state = MutableStateFlow<AgentTestState>(AgentTestState.Idle)
    val state: StateFlow<AgentTestState> = _state.asStateFlow()

    private val _transcript = MutableStateFlow<List<AgentTestLine>>(emptyList())
    val transcript: StateFlow<List<AgentTestLine>> = _transcript.asStateFlow()

    private val _muted = MutableStateFlow(false)
    val muted: StateFlow<Boolean> = _muted.asStateFlow()

    private var ws: WebSocket? = null
    private var recorder: AudioRecord? = null
    private var micJob: Job? = null
    private var player: AudioTrack? = null
    private var playerRate = SAMPLE_RATE
    private val audioLock = Any()
    @Volatile
    private var released = false

    fun start() {
        val st = _state.value
        if (st == AgentTestState.Connecting || st == AgentTestState.Live) return
        _state.value = AgentTestState.Connecting
        _transcript.value = emptyList()
        scope.launch {
            val token = FirebaseSession.idToken()
            if (token == null) {
                _state.value = AgentTestState.Failed(str(R.string.agents_test_sign_in))
                return@launch
            }
            val url = socketUrl(token)
            if (url == null) {
                _state.value = AgentTestState.Failed(str(R.string.agents_test_failed))
                return@launch
            }
            val request = Request.Builder().url(url).header("Authorization", "Bearer $token").build()
            ws = client.newWebSocket(request, listener)
        }
    }

    /**
     * The bearer token goes in the header, which our backend reads. The mobile contract also
     * names `?token=` (browsers cannot set WebSocket headers), so it is sent there too until
     * the engine settles on one; drop the query once the engine reads the header.
     */
    private fun socketUrl(token: String): HttpUrl? {
        val base = agentTestBaseUrl().toHttpUrlOrNull() ?: return null
        return base.newBuilder()
            .encodedPath("/agents/")
            .addPathSegment(agentId)
            .addPathSegment("test")
            .query(null)
            .addQueryParameter("token", token)
            .build()
    }

    fun setMuted(value: Boolean) {
        _muted.value = value
    }

    /** Hang up. Safe to call more than once. */
    fun stop() {
        // Let go of this socket now, so a quick "start again" opens a fresh one that the
        // delayed close below cannot touch.
        val socket = ws
        ws = null
        socket?.send("""{"type":"end"}""")
        stopAudio()
        if (_state.value == AgentTestState.Live || _state.value == AgentTestState.Connecting) {
            _state.value = AgentTestState.Ended
        }
        scope.launch {
            delay(1000)
            socket?.close(1000, "hang up")
        }
    }

    /** Callbacks from a socket we already hung up on must not change the new test. */
    private fun stale(socket: WebSocket): Boolean = ws != null && socket !== ws

    fun release() {
        released = true
        stopAudio()
        ws?.cancel()
        ws = null
        scope.cancel()
    }

    private fun addLine(role: String, text: String) {
        if (text.isBlank()) return
        val who = if (role == "agent" || role == "assistant") "agent" else "user"
        _transcript.value = _transcript.value + AgentTestLine(who, text.trim())
    }

    private val listener = object : WebSocketListener() {
        override fun onOpen(webSocket: WebSocket, response: Response) {
            if (stale(webSocket)) return
            // The contract has no "ready" message: the line is open as soon as the socket is.
            _state.value = AgentTestState.Live
            startMic(webSocket)
        }

        override fun onMessage(webSocket: WebSocket, text: String) {
            if (stale(webSocket)) return
            val msg = try { JSONObject(text) } catch (_: Exception) { return }
            when (msg.optString("type")) {
                "transcript" -> addLine(msg.optString("role"), msg.optString("text").ifBlank { msg.optString("content") })
                "audio_format" -> if (!released) synchronized(audioLock) { preparePlayer(msg.optInt("sample_rate", SAMPLE_RATE)) }
                // The caller talked over the agent: drop what is still queued to play.
                "interrupt", "clear" -> flushPlayback()
                "event" -> if (msg.optString("event") == "user_interrupt") flushPlayback()
                "end", "ended" -> {
                    stopAudio()
                    _state.value = AgentTestState.Ended
                }
                "error" -> {
                    stopAudio()
                    val status = msg.optInt("status")
                    _state.value = if (status == 404 || status == 501 || status == 503) {
                        AgentTestState.Failed(str(R.string.agents_test_not_ready), notReady = true)
                    } else {
                        AgentTestState.Failed(msg.optString("detail").ifBlank { str(R.string.agents_test_failed) })
                    }
                }
            }
        }

        override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
            // Audio still in flight after hang-up must not open a new speaker track.
            val st = _state.value
            if (stale(webSocket) || released || st is AgentTestState.Ended || st is AgentTestState.Failed) return
            synchronized(audioLock) {
                val track = player ?: preparePlayer(playerRate)
                val data = bytes.toByteArray()
                track.write(data, 0, data.size)
            }
        }

        override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
            webSocket.close(code, reason)
        }

        override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
            if (stale(webSocket)) return
            stopAudio()
            if (_state.value is AgentTestState.Live || _state.value is AgentTestState.Connecting) {
                _state.value = AgentTestState.Ended
            }
        }

        override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
            if (stale(webSocket)) return
            stopAudio()
            if (_state.value is AgentTestState.Ended || _state.value is AgentTestState.Failed) return
            val code = response?.code
            _state.value = if (code == 404 || code == 501 || code == 503) {
                AgentTestState.Failed(str(R.string.agents_test_not_ready), notReady = true)
            } else if (code == 401 || code == 403) {
                AgentTestState.Failed(str(R.string.agents_test_sign_in))
            } else {
                AgentTestState.Failed(str(R.string.agents_test_failed))
            }
        }
    }

    @SuppressLint("MissingPermission") // The screen asks for RECORD_AUDIO before start().
    private fun startMic(socket: WebSocket) {
        if (micJob != null || released) return
        val minBuf = AudioRecord.getMinBufferSize(SAMPLE_RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
        val rec = try {
            AudioRecord(
                MediaRecorder.AudioSource.VOICE_COMMUNICATION,
                SAMPLE_RATE,
                AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT,
                maxOf(minBuf, FRAME_BYTES * 4),
            )
        } catch (e: Exception) {
            _state.value = AgentTestState.Failed(str(R.string.agents_test_mic_unavailable))
            socket.close(1000, "no mic")
            return
        }
        if (rec.state != AudioRecord.STATE_INITIALIZED) {
            rec.release()
            _state.value = AgentTestState.Failed(str(R.string.agents_test_mic_unavailable))
            socket.close(1000, "no mic")
            return
        }
        // The agent's voice comes out of the speaker; without echo cancelling it hears itself.
        if (AcousticEchoCanceler.isAvailable()) AcousticEchoCanceler.create(rec.audioSessionId)?.enabled = true
        if (NoiseSuppressor.isAvailable()) NoiseSuppressor.create(rec.audioSessionId)?.enabled = true
        recorder = rec
        rec.startRecording()
        micJob = scope.launch {
            val buf = ByteArray(FRAME_BYTES)
            val silence = ByteArray(FRAME_BYTES)
            while (isActive) {
                val n = rec.read(buf, 0, buf.size)
                if (n <= 0) continue
                // Muted still sends silence so the agent's turn-taking keeps working.
                val frame = if (_muted.value) silence else buf
                socket.send(frame.toByteString(0, n))
            }
        }
    }

    private fun preparePlayer(rate: Int): AudioTrack {
        val existing = player
        if (existing != null && rate == playerRate) return existing
        existing?.let { it.stop(); it.release() }
        playerRate = rate
        val minBuf = AudioTrack.getMinBufferSize(rate, AudioFormat.CHANNEL_OUT_MONO, AudioFormat.ENCODING_PCM_16BIT)
        val track = AudioTrack.Builder()
            .setAudioAttributes(
                AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_VOICE_COMMUNICATION)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                    .build()
            )
            .setAudioFormat(
                AudioFormat.Builder()
                    .setSampleRate(rate)
                    .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                    .setChannelMask(AudioFormat.CHANNEL_OUT_MONO)
                    .build()
            )
            .setBufferSizeInBytes(maxOf(minBuf, rate))
            .setTransferMode(AudioTrack.MODE_STREAM)
            .build()
        track.play()
        player = track
        return track
    }

    private fun flushPlayback() = synchronized(audioLock) {
        player?.let {
            it.pause()
            it.flush()
            it.play()
        }
    }

    private fun stopAudio() = synchronized(audioLock) {
        micJob?.cancel()
        micJob = null
        recorder?.let {
            try { it.stop() } catch (_: Exception) { }
            it.release()
        }
        recorder = null
        player?.let {
            try { it.stop() } catch (_: Exception) { }
            it.release()
        }
        player = null
    }

    companion object {
        const val SAMPLE_RATE = 16000
        // 20 ms of 16 kHz 16-bit mono.
        const val FRAME_BYTES = SAMPLE_RATE / 50 * 2
    }
}
