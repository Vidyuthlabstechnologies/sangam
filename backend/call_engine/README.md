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
- Incoming calls (a business forwarding its existing number) are next.
