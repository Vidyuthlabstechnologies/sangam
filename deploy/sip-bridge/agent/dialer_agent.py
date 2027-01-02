"""UNTESTED PROTOTYPE. Places the outbound calls the engine queues for this box.

The box never accepts a connection from the internet, so the engine cannot
push "dial this number" to it. Instead this loop asks the engine every few
seconds for calls to place (short HTTPS requests, cheap on request-billed
Cloud Run, unlike a socket held open all day), then starts each one through
Asterisk's REST interface on loopback. When the callee answers, the dialplan
([ai-out] in extensions.conf) opens the call's media websocket to the engine.

Engine side (not built yet):
  GET  {ENGINE_HTTPS_URL}/asterisk/jobs        -> [{"call_id", "to", "from"}]
  POST {ENGINE_HTTPS_URL}/asterisk/jobs/{id}   <- {"status": "dialing"|"failed", "detail"}
both authenticated with X-Bridge-Box / X-Bridge-Secret. The engine keeps the
TRAI checks (calling window, consent, do-not-call list, A2P declaration) and
only ever queues a job that passed them.

Standard library only, so it runs on a bare Raspberry Pi OS or Debian.
"""

import base64
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

ENGINE = os.environ["ENGINE_HTTPS_URL"].rstrip("/")
BOX_ID = os.environ["BOX_ID"]
SECRET = os.environ["BRIDGE_SECRET"]
ARI = "http://127.0.0.1:8088/ari"
ARI_AUTH = "Basic " + base64.b64encode(
    f"dialer:{os.environ['ARI_PASSWORD']}".encode()
).decode()
POLL_SECS = float(os.environ.get("POLL_SECS", "3"))


def _engine(method: str, path: str, body: dict | None = None):
    req = urllib.request.Request(
        ENGINE + path,
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={
            "X-Bridge-Box": BOX_ID,
            "X-Bridge-Secret": SECRET,
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        raw = resp.read()
        return json.loads(raw) if raw else None


def _originate(job: dict) -> None:
    to = "".join(ch for ch in job["to"] if ch.isdigit() or ch == "+")
    query = urllib.parse.urlencode(
        {
            "endpoint": f"PJSIP/{to}@operator",
            "context": "ai-out",
            "extension": "s",
            "priority": "1",
            # Must be one of the business's own numbers on this trunk; the
            # operator drops anything else.
            "callerId": job["from"],
            "timeout": "40",
        }
    )
    body = json.dumps({"variables": {"SANGAM_CALL_ID": job["call_id"]}}).encode()
    req = urllib.request.Request(
        f"{ARI}/channels?{query}",
        method="POST",
        data=body,
        headers={"Authorization": ARI_AUTH, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=10):
        pass


def main() -> None:
    while True:
        try:
            jobs = _engine("GET", "/asterisk/jobs") or []
        except (urllib.error.URLError, TimeoutError, ValueError) as exc:
            print(f"engine poll failed: {exc}", flush=True)
            jobs = []
        for job in jobs:
            try:
                _originate(job)
                _engine("POST", f"/asterisk/jobs/{job['call_id']}", {"status": "dialing"})
            except Exception as exc:  # report and keep the loop alive
                print(f"call {job.get('call_id')} failed: {exc}", flush=True)
                try:
                    _engine(
                        "POST",
                        f"/asterisk/jobs/{job.get('call_id')}",
                        {"status": "failed", "detail": str(exc)[:200]},
                    )
                except Exception:
                    pass
        time.sleep(POLL_SECS)


if __name__ == "__main__":
    main()
