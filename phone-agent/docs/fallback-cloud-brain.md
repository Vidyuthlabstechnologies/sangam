# Fallback: same call box, own SIM, thinking in the cloud

Use this when the phone is too slow to think on its own (the phone test shows
the reply time), or for a business that wants better answers than a
2-billion-parameter model gives. It still needs **no phone line provider and no
new number**: the call stays on the business's own SIM, through the same call
box. Only the agent's hearing, thinking and speaking move to Sangam's call
engine (the Pipecat service in `backend/call_engine/`, Sarvam speech and LLM).

```
caller ── network ── business phone (own SIM) ══ Bluetooth ══ call box ── USB ── phone agent app
                                                                                  │
                                                     mobile data (WebSocket, PCM) │
                                                                                  ▼
                                                     Sangam call engine (Cloud Run, Mumbai)
                                                     Sarvam STT -> sarvam-105b -> Bulbul TTS
```

## What changes, what stays

| Part | Phone brain | Cloud brain |
|---|---|---|
| SIM, number, caller ID | business's own | same |
| Call box + Bluetooth + USB | yes | same |
| Hearing (speech to text) | IndicConformer on the phone | Sarvam STT in the call engine |
| Thinking | Gemma on the phone | `sarvam-105b-conversations` (PR #23 brain, tools, guard) |
| Speaking | phone's own voice | Bulbul v4 (chosen or cloned voice) |
| Internet during the call | not needed | ~2 x 256 kbit/s (16 kHz PCM) of mobile data |
| Cost per call minute | 0 | Sarvam only, about Rs 1.20-1.60 (no Plivo Rs 0.38) |
| Reply time | phone test decides | 1.4-2.8 s measured on the simulated call (PR #22) |

## The connection already exists

The call engine serves the app's in-app voice test:

```
WS /agents/{agent_id}/test?token=<Firebase ID token>
  binary frames both ways: 16 kHz mono PCM16
  text frames from the engine: {"type":"transcript","role":"user"|"agent","text":...}, {"type":"end"}
```

For the fallback, the phone agent app opens the same socket when the call
box reports call audio, and pipes:

- `AUDIO_UP` from the box -> resample 8/16 kHz to 16 kHz -> WebSocket
- WebSocket audio -> resample to the box's rate -> `AUDIO_DOWN`, paced at 20 ms

The engine does its own turn-taking (Silero VAD in Pipecat), so the app's
end-of-speech detector is bypassed in this mode.

## Work needed (not built yet)

1. **Call engine**: a `channel: "phone_box"` variant of the test socket that
   records the call as a real inbound/outbound call on the business's line
   (caller number from the box's `clip` event, sent as the first text frame:
   `{"type":"start","direction":"inbound","caller":"+91..."}`), counts minutes,
   and keeps transcripts like PR #22's phone calls. About 1 day.
2. **App**: a `Brain: on this phone | Sangam cloud` switch, the WebSocket pipe
   (OkHttp, about 150 lines) and sign-in for the token. Automatic switch: use
   the cloud when the last phone test's median reply was over ~3 s or mobile
   data is good; fall back to the phone brain when the socket fails mid-call
   ("one moment please" from the phone voice, then continue locally). About 2 days.
3. **Box**: no change.

## Rules that still apply

- Inbound answering (receptionist) is the safe use. Outgoing AI calls from a
  10-digit number count as A2P under TRAI's 2026 rules: service calls only,
  pre-declared to the operator, never promotional (those need 140-series).
- Tell callers they are talking to an AI (the greeting does this in the
  cloud agents; add it to the phone greeting before real use).
- One call at a time per phone and box.
