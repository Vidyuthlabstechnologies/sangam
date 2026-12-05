package com.sangam.app.network

import kotlinx.coroutines.*
import kotlinx.coroutines.flow.*
import okhttp3.*
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import org.json.JSONObject
import java.util.concurrent.TimeUnit

data class RealtimeEvent(
    val event: String,
    val data: JSONObject,
    val ts: Long = System.currentTimeMillis(),
)

sealed class RealtimeState {
    data object Disconnected : RealtimeState()
    data object Connecting : RealtimeState()
    data object Connected : RealtimeState()
    data class Error(val message: String) : RealtimeState()
}

object RealtimeClient {
    private val client = OkHttpClient.Builder()
        .pingInterval(20, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.SECONDS)
        .build()

    @Volatile
    private var ws: WebSocket? = null
    private var job: Job? = null
    private val scope = CoroutineScope(Dispatchers.IO + SupervisorJob())

    private val _events = MutableSharedFlow<RealtimeEvent>(extraBufferCapacity = 64)
    val events: SharedFlow<RealtimeEvent> = _events.asSharedFlow()

    private val _state = MutableStateFlow<RealtimeState>(RealtimeState.Disconnected)
    val state: StateFlow<RealtimeState> = _state.asStateFlow()

    private val _connectionCount = MutableStateFlow(0)
    val connectionCount: StateFlow<Int> = _connectionCount.asStateFlow()

    private val _lastEvent = MutableStateFlow<RealtimeEvent?>(null)
    val lastEvent: StateFlow<RealtimeEvent?> = _lastEvent.asStateFlow()

    private var reconnectAttempts = 0
    private val maxReconnectAttempts = 10
    private val baseDelay = 1000L

    private val callback = object : WebSocketListener() {
        override fun onOpen(webSocket: WebSocket, response: Response) {
            if (webSocket !== ws) return
            _state.value = RealtimeState.Connected
            reconnectAttempts = 0
            _connectionCount.value = _connectionCount.value + 1
            // A new socket starts with no subscriptions on the server.
            synchronized(subscriptions) { subscriptions.toList() }.forEach { sendSubscribe(webSocket, it) }
        }

        override fun onMessage(webSocket: WebSocket, text: String) {
            if (webSocket !== ws) return
            try {
                val json = JSONObject(text)
                val event = json.optString("event", "unknown")
                val data = json.optJSONObject("data") ?: JSONObject()

                if (event == "ping") {
                    webSocket.send("""{"event":"pong"}""")
                    return
                }

                val evt = RealtimeEvent(event, data, json.optLong("ts", System.currentTimeMillis()))
                _events.tryEmit(evt)
                _lastEvent.value = evt
            } catch (_: Exception) { }
        }

        override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
            webSocket.close(code, reason)
        }

        override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
            // A socket we already replaced or closed on purpose says nothing about the current one.
            if (webSocket !== ws) return
            ws = null
            _state.value = RealtimeState.Disconnected
            // The server closed a socket we still wanted (deploy, idle timeout): come back.
            if (wanted) scheduleReconnect()
        }

        override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
            if (webSocket !== ws) return
            ws = null
            _state.value = RealtimeState.Error(t.message ?: "Connection failed")
            // 401/403: the token is bad; retrying with the same session only hammers the server.
            val code = response?.code
            if (code == 401 || code == 403) return
            if (wanted) scheduleReconnect()
        }
    }

    /** True between start() and stop(). Reconnects happen only while the app wants the socket. */
    @Volatile
    private var wanted = false

    @Synchronized
    private fun connect(token: String) {
        if (!wanted) return
        closeSocket()
        _state.value = RealtimeState.Connecting
        val parsed = TokenManager.getServerUrl().toHttpUrlOrNull()
        if (parsed == null) {
            _state.value = RealtimeState.Error("Server URL is not valid")
            return
        }
        // OkHttp's HttpUrl accepts only http/https and throws on ws/wss.
        // newWebSocket takes the http(s) URL and upgrades it itself.
        val url = parsed.newBuilder()
            .encodedPath("/ws")
            .query(null)
            .build()
        // Token in a header, not the URL: URLs land in server request logs.
        val request = Request.Builder().url(url).header("Authorization", "Bearer $token").build()
        ws = client.newWebSocket(request, callback)
    }

    /** Workflows a screen asked to follow; sent again after every reconnect. */
    private val subscriptions = java.util.Collections.synchronizedSet(LinkedHashSet<String>())

    fun subscribeWorkflow(workflowId: String) {
        subscriptions.add(workflowId)
        ws?.let { sendSubscribe(it, workflowId) }
    }

    private fun sendSubscribe(socket: WebSocket, workflowId: String) {
        val msg = JSONObject()
            .put("event", "subscribe_workflow")
            .put("data", JSONObject().put("workflow_id", workflowId))
        socket.send(msg.toString())
    }

    /** Close the current socket without touching the reconnect budget. */
    private fun closeSocket() {
        val old = ws
        ws = null // set first, so the old socket's callbacks are ignored
        old?.close(1000, "Client closing")
    }

    @Synchronized
    private fun scheduleReconnect() {
        // Reset only on a successful open, so a server that keeps refusing is
        // not retried forever every second.
        if (reconnectAttempts >= maxReconnectAttempts) return
        reconnectAttempts++
        val delay = baseDelay * (1 shl (reconnectAttempts - 1).coerceAtMost(6))
        job?.cancel()
        job = scope.launch {
            delay(delay)
            // A fresh token: the old one may be what expired.
            val token = currentToken()
            if (token != null) connect(token)
        }
    }

    /** Safe to call from the main thread; the token is fetched on IO. Does nothing if already running. */
    fun start() {
        synchronized(this) {
            if (wanted && (ws != null || job?.isActive == true)) return
            wanted = true
            reconnectAttempts = 0
            job?.cancel()
            job = scope.launch {
                val token = currentToken() ?: return@launch
                connect(token)
            }
        }
    }

    private suspend fun currentToken(): String? = FirebaseSession.idToken()

    @Synchronized
    fun stop() {
        wanted = false
        job?.cancel()
        job = null
        closeSocket()
        reconnectAttempts = 0
        _state.value = RealtimeState.Disconnected
    }
}
