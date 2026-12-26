package com.sangam.phoneagent.callbox

import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.hardware.usb.UsbManager
import android.os.Build
import com.hoho.android.usbserial.driver.UsbSerialPort
import com.hoho.android.usbserial.driver.UsbSerialProber
import com.hoho.android.usbserial.util.SerialInputOutputManager
import com.sangam.phoneagent.Agent
import com.sangam.phoneagent.core.Business
import com.sangam.phoneagent.core.CallBoxProtocol
import com.sangam.phoneagent.core.Lang
import com.sangam.phoneagent.core.Pcm
import com.sangam.phoneagent.core.SpeechDetector
import com.sangam.phoneagent.speech.Voice
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * Talks to the ESP32 call box over its USB cable (USB OTG to this phone) and
 * runs the agent on live SIM calls: the box hears the call as a Bluetooth
 * headset, this class hears the caller through the box, thinks and answers on
 * the phone, and sends the answer back as the business's voice.
 */
class CallBox(
    private val ctx: Context,
    private val scope: CoroutineScope,
    private val agent: Agent,
    private val settings: () -> Settings,
) {
    data class Settings(val lang: Lang, val business: Business, val autoAnswer: Boolean)

    data class State(
        val usb: String = "not connected",
        val boxFound: Boolean = false,
        val phoneLinked: Boolean = false,
        val call: String = "idle",
        val caller: String = "",
        val audioRate: Int = 0,
        val agentSpeaking: Boolean = false,
        val log: List<String> = emptyList(),
        val turns: List<Agent.TurnStats> = emptyList(),
    )

    private val _state = MutableStateFlow(State())
    val state: StateFlow<State> = _state

    private var port: UsbSerialPort? = null
    private var io: SerialInputOutputManager? = null
    private val parser = CallBoxProtocol.Parser()
    private var detector = SpeechDetector()
    private var turnJob: Job? = null
    private var answerJob: Job? = null
    @Volatile private var speaking = false
    @Volatile private var quietUntil = 0L
    private val clock = SimpleDateFormat("HH:mm:ss", Locale.US)

    private fun log(msg: String) {
        val line = "${clock.format(Date())}  $msg"
        _state.value = _state.value.copy(log = (listOf(line) + _state.value.log).take(80))
    }

    private fun update(f: (State) -> State) { _state.value = f(_state.value) }

    // ---------------- USB ----------------

    fun connect() {
        val usb = ctx.getSystemService(UsbManager::class.java)
        val driver = UsbSerialProber.getDefaultProber().findAllDrivers(usb).firstOrNull()
        if (driver == null) {
            update { it.copy(usb = "no board found: plug the ESP32 in with a USB OTG adapter") }
            return
        }
        if (!usb.hasPermission(driver.device)) {
            val action = "${ctx.packageName}.USB_PERMISSION"
            val flags = if (Build.VERSION.SDK_INT >= 31) PendingIntent.FLAG_MUTABLE else 0
            val pi = PendingIntent.getBroadcast(ctx, 0, Intent(action).setPackage(ctx.packageName), flags)
            val receiver = object : BroadcastReceiver() {
                override fun onReceive(c: Context, i: Intent) {
                    ctx.unregisterReceiver(this)
                    if (usb.hasPermission(driver.device)) connect() else update { it.copy(usb = "USB permission refused") }
                }
            }
            if (Build.VERSION.SDK_INT >= 33) ctx.registerReceiver(receiver, IntentFilter(action), Context.RECEIVER_NOT_EXPORTED)
            else @Suppress("UnspecifiedRegisterReceiverFlag") ctx.registerReceiver(receiver, IntentFilter(action))
            usb.requestPermission(driver.device, pi)
            update { it.copy(usb = "asking for USB permission") }
            return
        }
        val conn = usb.openDevice(driver.device) ?: run { update { it.copy(usb = "could not open the board") }; return }
        val p = driver.ports[0]
        p.open(conn)
        p.setParameters(CallBoxProtocol.BAUD, 8, UsbSerialPort.STOPBITS_1, UsbSerialPort.PARITY_NONE)
        // DTR/RTS drive the board's reset and boot pins on DevKit boards: keep both released.
        try { p.dtr = false; p.rts = false } catch (_: Exception) {}
        port = p
        io = SerialInputOutputManager(p, object : SerialInputOutputManager.Listener {
            override fun onNewData(data: ByteArray) = onBytes(data)
            override fun onRunError(e: Exception) {
                log("USB stopped: ${e.message}")
                update { State(usb = "disconnected", log = it.log, turns = it.turns) }
            }
        }).also { it.start() }
        update { it.copy(usb = "connected (${driver.javaClass.simpleName.removeSuffix("SerialDriver")})") }
        log("USB open, waiting for the box")
        send("status")
    }

    fun disconnect() {
        io?.stop(); io = null
        try { port?.close() } catch (_: Exception) {}
        port = null
        update { it.copy(usb = "not connected", boxFound = false, phoneLinked = false) }
    }

    private fun write(bytes: ByteArray) {
        try { port?.write(bytes, 200) } catch (e: Exception) { log("write failed: ${e.message}") }
    }

    fun send(cmd: String) = write(CallBoxProtocol.command(cmd))

    // ---------------- calls ----------------

    fun answer() = send("answer")
    fun hangUp() = send("hangup")
    fun forgetPhone() = send("forget")

    /** Outgoing call from the business's own SIM. Only to a number the user owns or that consented. */
    fun dial(number: String) {
        val digits = number.filter { it.isDigit() || it == '+' }
        if (digits.length < 6) { log("enter a full number"); return }
        log("dialling $digits")
        send("dial $digits")
    }

    private fun onBytes(data: ByteArray) {
        for (f in parser.feed(data)) {
            when (f.type) {
                CallBoxProtocol.HELLO -> if (!_state.value.boxFound) { update { it.copy(boxFound = true) }; log("box found: ${f.text}") }
                CallBoxProtocol.EVENT -> onEvent(f.text)
                CallBoxProtocol.LOG -> log("box: ${f.text.trim()}")
                CallBoxProtocol.AUDIO_UP -> onCallAudio(f.payload)
            }
        }
    }

    private fun onEvent(json: String) {
        val e = CallBoxProtocol.field(json, "e") ?: return
        when (e) {
            "status" -> update {
                it.copy(boxFound = true, phoneLinked = CallBoxProtocol.field(json, "phone") == "true",
                    audioRate = CallBoxProtocol.field(json, "rate")?.toIntOrNull() ?: it.audioRate)
            }
            "bt" -> {
                val st = CallBoxProtocol.field(json, "state")
                update { it.copy(phoneLinked = st == "slc") }
                log("phone link: $st")
            }
            "paired" -> log("paired with ${CallBoxProtocol.field(json, "name")}")
            "setup" -> {
                val st = CallBoxProtocol.field(json, "state") ?: "idle"
                if (st == "incoming") {
                    update { it.copy(call = "ringing") }
                    log("incoming call")
                    if (settings().autoAnswer) {
                        answerJob?.cancel()
                        answerJob = scope.launch { delay(2500); if (_state.value.call == "ringing") { log("agent answers"); answer() } }
                    }
                } else if (st == "dialing" || st == "alerting") {
                    update { it.copy(call = st) }
                } else if (_state.value.call != "active") {
                    update { it.copy(call = "idle") }
                }
            }
            "clip" -> {
                val n = CallBoxProtocol.field(json, "number") ?: ""
                update { it.copy(caller = n) }
                log("caller: $n")
            }
            "call" -> {
                val active = CallBoxProtocol.field(json, "active") == "1"
                if (active) {
                    update { it.copy(call = "active") }
                    log("call connected")
                } else {
                    endConversation()
                    update { it.copy(call = "idle", caller = "") }
                    log("call ended")
                }
            }
            "audio" -> {
                val rate = CallBoxProtocol.field(json, "rate")?.toIntOrNull() ?: 0
                update { it.copy(audioRate = rate) }
                if (rate > 0) startConversation(rate) else endConversation()
                log(if (rate > 0) "call audio on, ${rate / 1000} kHz${if (rate == 8000) " (narrow band)" else " (wide band)"}" else "call audio off")
            }
            "ack" -> if (CallBoxProtocol.field(json, "ok") != "true") log("box could not: ${CallBoxProtocol.field(json, "cmd")}")
            "at" -> log("phone replied ${json.substringAfter("\"code\":").take(12)}")
        }
    }

    // ---------------- the conversation on the call ----------------

    private fun startConversation(rate: Int) {
        detector = SpeechDetector()
        agent.brain?.newCall()
        val s = settings()
        turnJob?.cancel()
        turnJob = scope.launch(Dispatchers.Default) {
            delay(600) // let the line settle after the audio link opens
            try {
                speakToCall(agent.voice.synthesize(s.business.greeting(s.lang), s.lang))
            } catch (e: Exception) {
                log("greeting failed: ${e.message}")
            }
        }
    }

    private fun endConversation() {
        turnJob?.cancel()
        speaking = false
        detector.reset()
        update { it.copy(agentSpeaking = false) }
    }

    private fun onCallAudio(payload: ByteArray) {
        val rate = _state.value.audioRate
        if (rate == 0 || speaking || System.currentTimeMillis() < quietUntil) return
        if (turnJob?.isActive == true) return // one turn at a time
        val shorts = Pcm.bytesToShorts(payload)
        val pcm16 = if (rate == 16000) shorts else Pcm.floatsToShorts(Pcm.resample(Pcm.shortsToFloats(shorts), rate, 16000))
        for (utterance in detector.push(pcm16)) {
            val s = settings()
            turnJob = scope.launch(Dispatchers.Default) {
                try {
                    val stats = agent.turn(Pcm.shortsToFloats(utterance), s.lang, s.business) { speakToCall(it) }
                    log("heard \"${stats.heard}\" -> \"${stats.reply}\" (answer ready in ${stats.firstAudioMs} ms)")
                    update { it.copy(turns = it.turns + stats) }
                } catch (e: Exception) {
                    log("turn failed: ${e.message}")
                }
            }
            break
        }
    }

    /** Sends agent speech down the call in real time, 20 ms per frame. */
    private suspend fun speakToCall(speech: Voice.Speech) {
        val rate = _state.value.audioRate
        if (rate == 0) return
        val pcm = Pcm.floatsToShorts(Pcm.resample(Pcm.shortsToFloats(speech.samples), speech.sampleRate, rate))
        val frame = rate / 50
        speaking = true
        update { it.copy(agentSpeaking = true) }
        try {
            val start = System.nanoTime()
            var i = 0
            var n = 0
            while (i < pcm.size && _state.value.audioRate != 0) {
                val end = minOf(i + frame, pcm.size)
                write(CallBoxProtocol.encode(CallBoxProtocol.AUDIO_DOWN, Pcm.shortsToBytes(pcm.copyOfRange(i, end))))
                i = end
                n++
                // Stay ~60 ms ahead of real time so the box never runs dry.
                val due = start + (n - 3) * 20_000_000L
                val wait = (due - System.nanoTime()) / 1_000_000
                if (wait > 0) delay(wait)
            }
            delay(80)
        } finally {
            speaking = false
            quietUntil = System.currentTimeMillis() + 300 // ignore the tail of our own voice
            detector.reset()
            update { it.copy(agentSpeaking = false) }
        }
    }
}
