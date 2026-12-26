"""Direct operator SIP trunk (Jio / Airtel / BSNL / Tata enterprise SIP) for the call engine.

Cloud Run carries HTTP and WebSocket only, so SIP and RTP end on a small
always-on VM (deploy/sip-trunk/). The pieces:

- `message`, `sdp`, `rtp`, `digest`, `signing`: plain-Python SIP parsing,
  SDP offer/answer, RTP packets, digest auth and the HMAC both sides sign
  with. No third-party imports, so the gateway and the tests share them.
- `gateway`: the daemon on the VM. It is the trunk's SIP peer, carries G.711
  RTP, and bridges each call to the engine's `/sip/ws` media websocket (the
  framing Asterisk's chan_websocket uses), the way Plivo's <Stream> does.
- `simulator` and `e2e`: a local operator SBC and the end-to-end run against it.

The engine side (routes `/sip/inbound`, `/sip/events`, `WS /sip/ws`, and the
`carrier: "sip"` choice on `POST /calls`) is in call_engine/server.py and
call_engine/media_ws.py.
"""
