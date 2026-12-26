# SIP bridge: the AI on a business's own operator line (UNTESTED PROTOTYPE)

**Nothing here has been built, run, or connected to a trunk.** It is a starting
point, written 26 Dec 2026 from the Asterisk and Pipecat docs. No call has been
made through it. Check every config against the Asterisk build you end up using.

## What it does

```
caller / callee (PSTN)
   |
operator (Airtel / Tata Tele / Jio / Vi / BSNL)  -- its own last mile --
   |
operator CPE / SBC at the business  (private address, on the order sheet)
   |  SIP + RTP, G.711, on the business LAN
Asterisk box at the business  (this folder: docker-compose up)
   |  one wss:// connection per call, OUT to the internet (port 443)
Call engine on Cloud Run, Mumbai  (/sip/ws, built for deploy/sip-trunk)
   |
Saaras -> sarvam LLM -> Bulbul  (same pipeline as the Plivo path)
```

- **Incoming:** a call to one of the business's numbers reaches Asterisk, which
  dials `WebSocket/sangam` (`chan_websocket`, Asterisk 20.16 / 21.11 / 22.6 / 23.0
  and newer). The engine gets 16 kHz PCM and the called number (`line`).
- **Outgoing:** the engine queues a call; `agent/dialer_agent.py` on the box
  picks it up within a few seconds and starts it through Asterisk on loopback,
  with the business's own number as caller ID. When the callee answers, the
  call opens its websocket to the engine.
- The box accepts no connection from the internet. Its only inbound traffic is
  SIP/RTP from the operator SBC on the LAN.
- Asterisk keeps a CDR of every call (`cdr.conf`, kept in a volume).

## Why on the business's premises

As of Sept to Oct 2026, every operator (Airtel, Jio, Tata Tele, Vi, BSNL)
delivers its SIP trunk over its own last mile to equipment at the business, on
private addressing. That makes the trunk unreachable from a cloud VM. This is
how the operators work, not a rule we found; see the research note for
sources. An Asterisk box on that LAN is the setup operators expect. It is
also the business's own EPABX, so Sangam does not host one. Hosting one for
businesses commercially may need DoT's Enterprise Communication Service
authorisation (rules notified 23 June 2026).

If an operator delivers the trunk over the internet, use `deploy/sip-trunk`
instead: a Python SIP gateway on a GCE VM, tested end to end against a local
SBC simulator. Check the authorisation question first.

## Setup (once a trunk exists)

1. Hardware: any small always-on Linux machine on the same LAN as the operator
   CPE (Raspberry Pi 5 / used mini PC), on a UPS, with internet access.
2. `cp bridge.env.example bridge.env` and fill it from the operator's order
   sheet (SBC address, port, transport, pilot number). `bridge.env` is
   gitignored (`*.env`).
3. For a registering trunk (username/password), swap the `[operator]` sections
   in `asterisk/pjsip.conf` for `asterisk/pjsip_register.conf.sample`.
4. `docker compose up -d --build`, then `docker compose exec asterisk asterisk -rx "pjsip show endpoints"`.
   The `operator` endpoint should be reachable (qualify) or registered.
5. Engine side: the engine now has a chan_websocket-framed media route,
   `/sip/ws`, built for the cloud SIP trunk (`deploy/sip-trunk`,
   `backend/call_engine/media_ws.py` for the serializer, `slin16`, `alaw`,
   `ulaw` and `slin` all accepted). It is reached after a signed
   `POST /sip/inbound`, which returns the per-call `ws_url`. For this box,
   the remaining work is a small AGI/ARI hook (or `agent/dialer_agent.py`)
   that makes that signed call and dials `WebSocket/` to the returned URL.
   That hook is not written. `engine_side/asterisk_ws_serializer.py` is kept
   only as the original sketch.
6. Test the incoming path first: call the DID from a mobile. Then test outgoing
   to a staff number. Do outgoing to customers only after step 2 below is done.

## What the business must do

1. **Trunk:** order an enterprise SIP trunk (or use the one it has) in the
   company's name. KYC is corporate: customer application form, company PAN,
   certificate of incorporation or MSME/Shops registration, GST, proof of
   address of the installation site, and an authorisation letter and ID for the
   signatory.
2. **Ask the operator for:** the parameter sheet (SBC IP, port, UDP/TCP, IP
   auth or REGISTER, From domain, codec, A-law or u-law), the DID range and
   pilot number, caller-ID rules (which numbers may be presented), the
   channel count, and how the CPE hands off on the LAN (an Ethernet port and
   subnet for the box).
3. **Declare AI calling:** under TRAI's TCCCPR Third Amendment (18 Sep 2026),
   calls placed by software with an artificial voice count as A2P calls. They
   must be declared to the operator in advance, with the numbers they come
   from. An undeclared one is treated as spam.
4. **Sales calls:** promotional calls must come from a 140xx number after the
   business registers as a sender on the operator's DLT platform, with DND
   scrubbing. They cannot come from the business's normal number. BFSI
   entities and government must make service calls from 1600xx.
5. Consent: recording notice, and consent records under the DPDP Act.
