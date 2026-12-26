# Call box serial protocol (v1)

The call box (ESP32, `callbox-firmware/`) and the phone agent app talk over the
board's USB-to-serial chip at **921600 baud, 8N1**, through a USB OTG cable.
DTR and RTS stay low (on DevKit boards they reset the chip).

## Frame

```
A5 5A | type (1 byte) | length (2 bytes, little endian) | payload (0..1024) | checksum (1 byte)
checksum = XOR of type, both length bytes and every payload byte
```

The app's parser resyncs on `A5 5A`, so the ESP32 ROM boot text (115200 baud
noise) and bad frames are skipped.

| type | direction | payload |
|---|---|---|
| `0x01` HELLO | box -> app, every 3 s | `{"box":"sangam-callbox","proto":1,"fw":"1.0"}` |
| `0x02` EVENT | box -> app | flat JSON, below |
| `0x03` LOG | box -> app | log line text (the box has no other console) |
| `0x10` AUDIO_UP | box -> app | PCM 16-bit LE mono: the caller's voice |
| `0x20` COMMAND | app -> box | ASCII command, below |
| `0x21` AUDIO_DOWN | app -> box | PCM 16-bit LE mono: the agent's voice |

Audio runs at the rate the phone chose for the Bluetooth call link: 8000 Hz
(CVSD, narrow band) or 16000 Hz (mSBC, wide band), announced in the `audio`
event. The app sends 20 ms frames in real time, about 60 ms ahead; the box
buffers up to 0.5 s and fills gaps with silence.

## Events (box -> app)

| `e` | fields | meaning |
|---|---|---|
| `status` | `phone`, `peer`, `call`, `setup`, `rate`, `underruns` | snapshot, every 3 s and on `status` |
| `bt` | `state` (`disconnected`, `connecting`, `connected`, `slc`), `peer` | Bluetooth link with the phone; `slc` = ready for calls |
| `paired` / `pair_failed` | `name` / `status` | pairing result |
| `setup` | `state` (`idle`, `incoming`, `dialing`, `alerting`) | call setup |
| `clip` | `number` | caller's number |
| `ring` | | ring indication |
| `call` | `active` (0/1) | a call is up / has ended |
| `audio` | `state` (`on`/`off`), `rate` | call audio is flowing through the box |
| `ack` | `cmd`, `ok` | result of a command |
| `at` | `code`, `cme` | the phone's reply to an AT command |

## Commands (app -> box)

`status`, `answer`, `hangup`, `dial <number>`, `dtmf <digit>`, `audio_on`,
`audio_off`, `connect` (reconnect to the last phone), `forget` (remove pairing).
