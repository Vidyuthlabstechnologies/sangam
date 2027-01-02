# SIP trunk: our own operator line (Jio / Airtel / BSNL / Tata) in the cloud

This folder sets up Sangam's own platform line on an operator enterprise SIP
trunk, running next to Plivo. The trunk ends on one small always-on VM in Mumbai.
The conversation itself stays on Cloud Run, in the same Pipecat pipeline that
Plivo calls use.

**Status (26 Dec 2026):** the code was tested end to end against a local
operator-SBC simulator (`python -m call_engine.sip.e2e`, 19/19 checks), and
there are 39 CI tests in `backend/tests/test_sip_trunk.py`. It has **not** been
connected to a real operator. See "What is not proven" below.

## How it fits together

```
caller / callee (PSTN)
   |
operator SBC (Jio / Airtel / BSNL / Tata)        IP-authenticated (or REGISTER)
   |  SIP UDP 5060 + RTP UDP 10000-10200, G.711 A-law/u-law, from SBC IPs only
GCE VM "sangam-sipgw", e2-small, asia-south1, static IP
   |  backend/call_engine/sip/gateway.py: SIP UA + RTP (B2BUA), systemd
   |  - POST {engine}/sip/inbound   (signed)      which agent answers this DID?
   |  - wss {engine}/sip/ws         one per call   G.711 frames both ways
   |  - POST {engine}/sip/events    (signed)      answered / ended / RTP counts
   |  <- POST http://<internal-ip>:8088/dial (signed, over Direct VPC egress)
Call engine on Cloud Run (backend/call_engine/server.py)
   |  backend: GET /internal/lines/by-number/{digits}, POST /internal/calls
Saaras STT -> LLM -> Bulbul TTS   (the same pipeline as Plivo)
```

- **Incoming calls:** the gateway answers `100 Trying` and then `180 Ringing`,
  and asks the engine which agent owns the called number. It tries the
  Request-URI, then To, P-Called-Party-ID, Diversion and History-Info, so one
  trunk can carry many tenants' DIDs, and a call forwarded from a business's
  own number is routed by the DID it was forwarded to. An unknown DID gets a
  404, a busy line a 486, and a backend failure a 480. The call is never
  answered, so the caller is never billed for those cases.
- **Outgoing calls:** `POST /calls` with `"carrier": "sip"` (or the backend's
  `carrier` for the line, or `CALL_ENGINE_CARRIER=sip`). It runs the same guards
  as Plivo: an Indian number only, the 09:00 to 21:00 IST window, the slot cap,
  the AI disclosure and the recording notice. The caller ID must be one of
  `SIP_CALLER_IDS`. The gateway answers digest challenges (401/407) and sends
  CANCEL when the ring timeout passes.
- **Handover to a person:** the gateway dials the person through the trunk,
  with our DID as caller ID and the caller's codec. It then bridges the two RTP
  streams and lets the agent go. If the person does not answer or is busy, the
  agent stays on the line and says it could not connect.
- **Security:**
  - SIP and RTP are accepted only from `SIPGW_TRUNK_ALLOW_IPS`. The firewall
    applies the same allowlist again.
  - The engine and the gateway sign every request to each other with HMAC
    (`X-Sangam-Signature`, `SIP_GATEWAY_SECRET`, a 5-minute window).
  - Each call's websocket URL carries its own token.
  - The control port is reachable only from Cloud Run's VPC egress range.
- **Billing:** the operator bills in pulses. The engine rounds SIP minutes up
  to `CALL_RATE_SIP_PULSE_SECONDS` (default 60) at `CALL_RATE_SIP_PER_MIN`
  (default ₹0.40). Both values are **placeholders** until the tariff is known.
  The person leg of a handover is billed as a separate leg.

## Why a small Python gateway, not Asterisk or Pipecat's SIP transport

- **Asterisk:** `chan_websocket` needs Asterisk 20.16 / 22.5 or newer. Ubuntu
  24.04 ships 20.6, so it would mean building from source. The gateway has no
  dependency except aiohttp, and the e2e test runs it as is.
  `deploy/sip-bridge` (Asterisk at the business's premises) can use the same
  `/sip/ws` framing later.
- **Pipecat SIP transport:** it runs the bot on the SIP host. That would be a
  second copy of the pipeline, kept away from Cloud Run's scaling and the
  Plivo path.
- **What the gateway is:** a B2BUA of about 1,100 lines. G.711 passes through
  it untouched and the engine decodes it. On a quiet line it sends comfort
  silence on a 20 ms clock. It also handles symmetric RTP latching, RFC 4733
  DTMF, UDP retransmissions (T1/T2/Timer B), session timers, an OPTIONS
  keepalive and an optional REGISTER mode.

## What to ask the operator for (parameter sheet)

| Item | Why | Goes into |
|---|---|---|
| SBC signalling IP(s) and port, UDP or TCP | where INVITEs go | `-TrunkHost`, `-TrunkPort` |
| SBC media IP(s) | RTP may come from other addresses | `-SbcIps` (every one) |
| Authentication: IP whitelist or REGISTER (username/password, registrar, expiry) | ours is IP by default | `-AuthMode`, `-TrunkUsername`, password prompt |
| Our IP to whitelist | give them `SIPGW_PUBLIC_IP` from the script | (output) |
| From / To domain | some SBCs reject the wrong host part | `-TrunkDomain` |
| Number format in R-URI/To and in From/PAI (`+91…`, `91…`, `0…`, 10 digits) | routing and caller ID | `-NumberStyle`, `-CallerIdStyle` |
| Codec (A-law or u-law), ptime | Indian networks usually PCMA, 20 ms | `-Codecs` |
| DTMF mode | we support RFC 4733 (telephone-event) only, not SIP INFO or in-band | (check) |
| DID range and pilot number | which numbers we route | backend lines + `-CallerIds` |
| Caller-ID rules: which numbers may be presented; is P-Asserted-Identity required? | outbound gets rejected otherwise | `-CallerIds`, `SIPGW_SEND_PAI` |
| Concurrent channels | cap | `-MaxCalls` |
| Session timers, 100rel/PRACK, re-INVITE behaviour | interop | see "not proven" |
| Diversion / History-Info on forwarded calls | multi-tenant routing of forwards | (check) |
| Pulse size and per-minute rate | billing | `CALL_RATE_SIP_*` on the engine |
| Delivery: over the internet to a public IP, or only on their last mile / MPLS to CPE | see the caveat below | — |

## Firewall, IP and network

- **Static IP:** one regional premium-tier IPv4, `sangam-sipgw-ip`. It is the
  VM's only public address. Use it for SIP and RTP, and give it to the operator.
- **Ingress rules,** all aimed at the VM's network tag:
  - `udp:5060,tcp:5060` from the SBC IPs only.
  - `udp:10000-10200` from the SBC IPs only. That is 100 calls of RTP: one even
    port per leg, RTCP not used.
  - `tcp:8088` from the Cloud Run Direct VPC egress subnet only (`-EgressRange`,
    default `10.160.0.0/20`, the default asia-south1 subnet).
  - `tcp:22` from IAP (`35.235.240.0/20`) only. Deploys use
    `gcloud compute ssh --tunnel-through-iap`.
- **Engine to gateway:** the engine is given Direct VPC egress with
  `--vpc-egress private-ranges-only`. It reaches `http://<internal-ip>:8088`,
  and its other traffic (Sarvam, Plivo, the backend) still goes out directly.
  There is no Serverless VPC Access connector to pay for.
- **Gateway to engine:** the gateway calls the engine's public `https://` URL.
  Its inbound and events calls are signed, and each websocket uses its own
  per-call token.

## Deploy

**You** run this after the operator's sheet arrives. It is not run from CI,
and it was not run when this folder was written.

```powershell
./deploy/sip-trunk/deploy-sip-trunk.ps1 -DryRun -TrunkHost 198.51.100.20     # prints every step
./deploy/sip-trunk/deploy-sip-trunk.ps1 -TrunkHost <sbc> -SbcIps <sbc1>,<sbc2> `
    -CallerIds 9180XXXXXXXX -WireEngine
```

It does the following:

1. Reserves the IP.
2. Generates `sangam-sip-gateway-secret` in Secret Manager (India only), and
   stores `sangam-sip-trunk-password` too in register mode.
3. Creates the VM service account, which can read only those secrets.
4. Creates the four firewall rules and the e2-small Ubuntu 24.04 VM.
5. Copies `backend/call_engine/{__init__.py,sip/}` and this folder to the VM.
6. Runs `bootstrap.sh`, which sets up the venv, aiohttp, the `sipgw` user and
   the `sangam-sipgw.service` systemd unit.
7. With `-WireEngine`, points the engine at the gateway (Direct VPC egress,
   `SIP_GATEWAY_URL`, `SIP_GATEWAY_SECRET`, `SIP_CALLER_IDS`,
   `CALL_ENGINE_CARRIER`).

The secrets are never written into the image, the bundle or `gateway.env`.
`fetch-secrets.sh` reads them at every service start into
`/opt/sangam/secrets.env` (mode 0600). `gateway.env.example` lists every
setting.

Logs: `gcloud compute ssh sangam-sipgw --tunnel-through-iap -- journalctl -u sangam-sipgw -f`.
Health: `curl http://127.0.0.1:8088/health` on the VM. It reports
`trunk_reachable` (OPTIONS ping), `registered`, the active calls and the free
RTP ports. The engine's `/health` has a `sip` block.

## Monthly cost (asia-south1, on demand, approximate)

| Item | Approx. USD/month |
|---|---|
| e2-small VM (2 shared vCPU, 2 GB), 730 h | ~$15 |
| Static external IPv4 in use | ~$3.6 |
| 10 GB pd-balanced boot disk | ~$1.1 |
| Egress: G.711 RTP is about 87 kbit/s per direction, about 0.65 MB per minute to the SBC; 10,000 min/month ≈ 6.5 GB | ~$0.8 |
| Direct VPC egress (no connector), Secret Manager, IAP | ~$0 |
| **Total** | **~$20 (about ₹1,700)** |

These are list-price estimates from memory. They were not checked live today,
so confirm them in the Google Cloud pricing calculator. A 1-year committed-use
discount cuts the VM's cost by about a third. Operator per-minute and pulse
charges, and the DID rental, are extra. Cloud Run costs are unchanged.

## Testing without a trunk

From `backend/`:

```bash
pytest tests/test_sip_trunk.py -q          # 39 tests, no network, no Sarvam/Plivo
python -m call_engine.sip.e2e --out /tmp/sip-e2e   # real UDP/RTP on loopback; needs ffmpeg
```

The e2e run starts the real engine (uvicorn), runs the gateway as a separate
process, and starts `call_engine/sip/simulator.py`, which plays the operator
SBC: it sends challenges, rings, answers, sends RTP and sends BYE. Speech
recognition, the LLM and speech synthesis are fakes, and the backend is a mock
transport. It runs five scenarios:

1. An inbound call to a clinic DID (A-law).
2. A call routed by the To header behind a pilot number.
3. An unknown DID, which gets a 404 and is never answered.
4. An outbound call: refused at night, refused for a non-Indian number,
   refused for a foreign caller ID, then dialled with a 407 digest retry
   (u-law).
5. A handover: first the person is busy, then the call connects and the two
   legs are bridged.

It writes WAV files, `gateway.log` and `report.json`.

## What is not proven (check with the first real trunk)

- **Interop with a real SBC:** header quirks, the number formats it really
  sends, whether it sends Diversion or History-Info on forwarded calls, and
  whether it requires PAI or Privacy.
- **Transports and protocol features not built:** TCP/TLS signalling, SRTP,
  100rel/PRACK, and re-INVITE hold or codec change. The gateway answers a
  re-INVITE with its own SDP but does not renegotiate.
- **REGISTER mode against a live registrar.** It was tested only through
  digest on INVITE.
- **NAT:** GCE uses 1:1 NAT, so SDP and Contact carry `SIPGW_PUBLIC_IP`. This
  is set up but not yet tested on a VM.
- **Operator caller-ID policy** for the DIDs we present.
- **Recording of SIP calls:** the notice is spoken, but no audio is stored yet.
- **Latency:** a Cloud Run cold start while the call rings. The gateway waits
  up to 12 s for `/sip/inbound`. With `--min-instances 0`, the first call after
  a quiet spell may ring longer.
- **Single instance:** call state is in memory on one engine instance
  (`--max-instances 1`), as with Plivo today.
- **The tariff:** `CALL_RATE_SIP_*` are placeholders.

## The big caveat: will an operator deliver to a cloud IP at all?

See `deploy/sip-bridge/README.md`. As of late 2026, Indian operators normally
deliver enterprise SIP trunks over their own last mile to CPE at the
customer's premises, on private addressing, and not to a public cloud IP.
Before ordering, ask whether they will terminate the trunk on a public static
IP in GCP Mumbai, or over an interconnect or IPsec. If they will only deliver
to premises, there are two options:

- Run the same gateway (or the Asterisk bridge) on a box at the premises, with
  outbound internet access.
- Use an operator or CPaaS that offers SIP over the internet.

Separately, check whether hosting this for other businesses needs DoT's
**Enterprise Communication Service** authorisation (rules notified 23 June
2026). Also register the AI-calling use under the TRAI TCCCPR rules before
making outbound customer calls.
