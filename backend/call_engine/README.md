# Call engine (own call loop)

Our own phone-call loop, so a call no longer goes through Sarvam Voice Agents:

```
Plivo phone line  ->  Pipecat  ->  Saaras v4 (hearing)  ->  sarvam-105b-conversations (thinking)
                                ->  Bulbul v4 Flash / v3 (speaking)  ->  back to Plivo
```

It runs as its own service (one instance per region), separate from the main
backend, and keeps a cost meter on every call (`costs.py`). Sarvam Voice Agents
stay as the backup path.

## Files

- `agent.py`: what an agent is (business, language, instructions, voice, opening line with AI disclosure).
- `bot.py`: the Pipecat pipeline for one call, plus usage metering.
- `plivo.py`: starting a call on Plivo, the answer XML, per-call signed callback URLs.
- `server.py`: FastAPI service (`POST /calls`, Plivo answer/hangup callbacks, media websocket).
- `costs.py`: per-call cost in rupees from measured usage. Rates can be overridden with `CALL_RATE_*` env vars.
- `simulate_call.py`: a full call against real Sarvam services with a scripted caller, no phone line.

## Run locally

From `backend/`:

```bash
pip install -r call_engine/requirements.txt
export SARVAM_API_KEY=...            # never commit it
python -m call_engine.simulate_call --out /tmp/sim --voice kavya_hi_conversational
```

This writes `agent.wav` (what the agent said) and `report.json` (turns, response
times, transcript, usage, cost). A run costs about Rs 1.50 of Sarvam usage.

Real calls need `PLIVO_AUTH_ID`, `PLIVO_AUTH_TOKEN`, `PLIVO_FROM_NUMBER`,
`CALL_ENGINE_PUBLIC_URL` (https URL Plivo can reach) and `CALL_ENGINE_SECRET`
(sent as `X-Call-Engine-Secret` on `POST /calls`).

```bash
uvicorn call_engine.server:app --port 8080
```

Calls are refused outside 09:00 to 21:00 IST, and with 429 when
`CALL_ENGINE_MAX_ACTIVE_CALLS` (default 4) are already running.

## Incoming calls from a business's existing number

The business keeps its number and sets call forwarding on it (all calls, or
only when busy or unanswered) to its Plivo line. The engine answers calls to
that line with the agent named for it in `CALL_ENGINE_LINES`:

```json
{ "918012345678": { "business": "ML Dynamic Solutions", "language": "hi",
                    "instructions": "Answer questions about site visits and book one." } }
```

In Plivo, an Application with Answer URL `<engine>/plivo/inbound` and Hangup
URL `<engine>/plivo/inbound/hangup` (both POST) is assigned to the line. Both
routes accept only requests carrying a valid `X-Plivo-Signature-V3`. A call to
a line with no agent, or while every call slot is busy, is hung up unanswered
so the caller pays nothing. The greeting says the caller is speaking to an AI
assistant. Forwarding is incoming only: calls the agent places still show the
Plivo number, as Indian rules require of cloud lines.

On a mobile number, forwarding is set from the phone (`**21*<line>#` for all
calls, `**67*` busy, `**61*` unanswered, `**62*` unreachable; `##002#` cancels).
Forwarded minutes may be charged by the business's own operator.

## Handing a call to a person

Give the agent a `handover_number` (Indian, `+91XXXXXXXXXX`). The model then
has a `transfer_to_human` tool and is told to offer a colleague when the caller
asks for a person or is upset. The engine (not the model) says a short
"connecting you to a colleague" line, waits for it to play, and asks Plivo's
Transfer Call API (`POST /v1/Account/{auth_id}/Call/{call_uuid}/`,
`legs=aleg`) to fetch `/plivo/transfer?call=..&t=..`, which answers
`<Dial callerId="<our line>"><Number>handover_number</Number></Dial>`. How the
Dial ended (`DialStatus`) comes back to `/plivo/transfer/done`; if nobody
answers, Plivo's own voice apologises and hangs up. The app can do the same
for a live call with `POST /calls/{id}/transfer` (`X-Call-Engine-Secret`,
optional `{"number": "+91...", "reason": "..."}`). `GET /calls/{id}` shows
`transfer` (status, who asked, `dial_status`). With a handover number, Plivo's
call `time_limit` gets 30 extra minutes for the person's part; the agent's
own limit still ends the AI part.

## Recording

`record_calls: true` adds a recording notice to the opening line (Hindi or
English; a custom first line gets it too unless it already mentions
recording) and puts `<Record recordSession="true" redirect="false">` ahead of
the `<Stream>` in the answer XML. Plivo posts `RecordUrl` and
`RecordingDuration` to `/plivo/recording?call=..&t=..` at hangup; `GET
/calls/{id}` shows them under `recording`.

## Deploy (Cloud Run, Mumbai)

`deploy/cloudrun/deploy-call-engine.ps1` (run it yourself; `-DryRun` first).
Request-based billing, no minimum instance, 1 vCPU / 1 GiB, one instance.
Measured on a simulated call: about 0.2 vCPU and 220 MB per call, so one
instance carries about 4 calls. Cost: about Rs 0.15 per call minute when a call
runs alone, Rs 0.04 when 4 overlap, and free inside Cloud Run's monthly free
allowance (180,000 vCPU-seconds, shared with the main backend). No GPU.

## Not done yet

- Agents and call records live in memory; they move to the main database next.
- No per-tenant switch between this engine and Sarvam Voice Agents yet.
- No live call has been made; that waits for a Plivo account and test number.
  Untested on a real line: that `<Record recordSession>` and the bidirectional
  `<Stream>` run together, that the recording keeps going after a transfer, and
  Plivo's Hindi `<Speak>` voice for the no-answer apology.
- Incoming calls work by forwarding; the business's own operator line (SIP) is next.
- With no warm instance, the first incoming call after a quiet spell may ring a
  few seconds longer while the engine starts (not measured yet).
