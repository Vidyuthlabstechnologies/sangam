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

- `agent.py`: an inline agent (business, language, instructions, voice, opening line with AI disclosure).
- `runtime.py`: what a call runs from, the backend's agent runtime (`docs/contracts/AGENT_API.md`); an inline agent is turned into one.
- `backend_client.py`: the backend's internal routes (register a call, post events, run tools, look up a line).
- `bot.py`: the Pipecat pipeline for one call (phone or the app's voice test), tool calls, reply guard, usage metering.
- `plivo.py`: starting a call on Plivo, the answer XML, per-call signed callback URLs.
- `server.py`: FastAPI service (`POST /calls`, Plivo answer/hangup callbacks, media websocket).
- `media_ws.py`: Pipecat serializer for chan_websocket framing (`/sip/ws`: MEDIA_START, G.711/slin frames, HANGUP, FLUSH_MEDIA).
- `sip/`: the SIP trunk gateway (`gateway.py`, run on the VM), SIP/SDP/RTP/digest helpers, request signing, and the SBC simulator plus `e2e.py`.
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

## Agents from the backend

With `BACKEND_URL` (the main backend, e.g. `https://api.example.in`) and the
same `CALL_ENGINE_SECRET` on both services, agents come from the backend:

| Route | Body | What happens |
|---|---|---|
| `POST /calls` | `{to, agent_id, tenant_id?, campaign_contact_id?}` | `POST /internal/calls` (outbound, engine `own`), then Plivo dials with the runtime's limits. Returns the backend's `call_id`. A backend refusal (404, 403) is passed through and nothing is dialled. |
| `POST /calls` | `{to, agent}` | inline agent, as before, no backend |
| `POST /plivo/inbound` | Plivo | `CALL_ENGINE_LINES` first; else `GET /internal/lines/by-number/{digits}`, then `POST /internal/calls` (inbound). Unknown or disabled line: hung up unanswered |
| `WS /agents/{agent_id}/test?token=` | 16 kHz mono PCM16 both ways, JSON `{"type":"transcript","role":"user"\|"agent","text"}` and `{"type":"end"}` | the app's voice test: registered with `channel: "app_test"`, the user's Firebase token passed as `Authorization: Bearer` for the backend to check. No Plivo, phone cost 0, takes a call slot |

The pipeline runs from the runtime: system prompt, opening line (spoken word
for word), voice and pace, LLM settings, turn limits and tools. For each
tool call the engine speaks the tool's `x_sangam.filler` at once, then asks
`POST /internal/calls/{id}/tools/{name}` (timeout `timeout_s` + 1 s; on
failure a short "sorry, our team will get back to you" line). `action:
"transfer"` hands the call over (below) to `data.number`; `action: "end"`
lets the last words play and hangs up. When `agent_brain` is installed, every
sentence of a reply passes `agent_brain.guard.guard_reply(text, facts,
context)` before TTS.

Registered calls post events to `POST /internal/calls/{id}/events`:
`answered`, `turn` (caller and agent, as they happen), `transfer`,
`recording`, and once `ended` (billed seconds, hangup cause, usage, cost),
sent when both the media stream has closed and Plivo's hangup callback has
come, or 20 s after the first of them.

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

## Vobiz

A business that passed its identity check has its own Vobiz sub-account and
number. Before each call the engine asks the backend
(`GET /internal/phone-number?tenant_id=`) and then dials, hands over and hangs
up with that sub-account's keys, on the `/vobiz/*` routes. A business whose
number is not ready gets a 409 and is not dialled.

The engine needs `VOBIZ_AUTH_ID` and `VOBIZ_AUTH_TOKEN` (the main account,
which signs every webhook). `VOBIZ_FROM_NUMBER` is optional, for calls that are
not from a business's own number. The backend points each number at
`<engine>/vobiz/inbound`, so its `CALL_ENGINE_URL` must be the engine's
`CALL_ENGINE_PUBLIC_URL`.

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

## Our own operator SIP trunk (carrier "sip")

Besides Plivo, the engine can place and take calls on an enterprise SIP trunk
(Jio / Airtel / BSNL / Tata). SIP and RTP end on a small VM that runs
`sip/gateway.py`. Each call reaches the engine as a websocket on `/sip/ws`
(chan_websocket framing, G.711, `media_ws.py`), and the same pipeline runs it.

- Incoming: the gateway calls signed `POST /sip/inbound`. It tries the
  Request-URI, then To, Diversion and the other headers, against the backend's
  lines (one trunk, many tenants' DIDs).
- Outgoing: `POST /calls` with `"carrier": "sip"` and optionally
  `"from_number"`, which must be one of `SIP_CALLER_IDS`. The backend's
  `/internal/calls` reply may also set `carrier` and `caller_id`. All the
  Plivo guards apply.
- Env: `SIP_GATEWAY_URL`, `SIP_GATEWAY_SECRET`, `SIP_CALLER_IDS`,
  `SIP_DEFAULT_CALLER_ID`, `CALL_ENGINE_CARRIER` (default `plivo`), and
  `CALL_RATE_SIP_PER_MIN` / `CALL_RATE_SIP_PULSE_SECONDS` (placeholders).
- Tests: `tests/test_sip_trunk.py`. The loopback end-to-end run, with an SBC
  simulator, is `python -m call_engine.sip.e2e --out /tmp/sip-e2e`.
- Deploy, the operator parameter sheet, the firewall rules and the cost are in
  `deploy/sip-trunk/README.md`.

## Recording

`record_calls: true` adds a recording notice to the opening line (Hindi or
English; a custom first line gets it too unless it already mentions
recording) and puts `<Record recordSession="true" redirect="false">` ahead of
the `<Stream>` in the answer XML. Plivo posts `RecordUrl` and
`RecordingDuration` to `/plivo/recording?call=..&t=..` at hangup; `GET
/calls/{id}` shows them under `recording`.

## Deploy (Cloud Run, Mumbai)

`deploy/cloudrun/deploy-call-engine.ps1` (run it yourself; `-DryRun` first).
The image is built from `backend/` as context (`call_engine/Dockerfile` via
`call_engine/cloudbuild.yaml`), so it holds `call_engine/` and its sibling
`agent_brain/`; the script stops if `backend/agent_brain/__init__.py` is
missing. Locally: `docker build -f call_engine/Dockerfile .` from `backend/`.

- `-Stage staging` deploys `sangam-call-engine-staging` with its own
  `sangam-staging-*` secrets (a fresh engine secret) and `USE_FIXTURES=true`;
  production keeps `sangam-call-engine` and the `sangam-*` names.
- `-NoTraffic` puts a new revision on an existing service behind the tag
  `candidate` with no traffic (a first deploy takes traffic as usual).
- `-NonInteractive` never prompts and stops on a missing required secret;
  Plivo secrets stay optional.
- `BACKEND_URL` comes from `-BackendUrl` or the stage's backend service
  (`sangam-backend` / `sangam-backend-staging`). `CALL_ENGINE_SECRET` is the
  same secret the backend reads.
- The last line printed is `SERVICE_URL=<url>` (the candidate's URL with
  `-NoTraffic`).

Request-based billing, no minimum instance, 1 vCPU / 1 GiB, one instance.
Measured on a simulated call: about 0.2 vCPU and 220 MB per call, so one
instance carries about 4 calls. Cost: about Rs 0.15 per call minute when a call
runs alone, Rs 0.04 when 4 overlap, and free inside Cloud Run's monthly free
allowance (180,000 vCPU-seconds, shared with the main backend). No GPU.

## Not done yet

- Live call state is in memory (one instance); the record of each call is the backend's.
- No per-tenant switch between this engine and Sarvam Voice Agents yet.
- No live call has been made; that waits for a Plivo account and test number.
  Untested on a real line: that `<Record recordSession>` and the bidirectional
  `<Stream>` run together, that the recording keeps going after a transfer, and
  Plivo's Hindi `<Speak>` voice for the no-answer apology.
- Incoming calls work by forwarding; the business's own operator line (SIP) is next.
- With no warm instance, the first incoming call after a quiet spell may ring a
  few seconds longer while the engine starts (not measured yet).
