"""HTTP digest auth for SIP (RFC 3261 22, RFC 2617): REGISTER-style trunks.

IP-authenticated trunks never challenge. A registering trunk answers
REGISTER and INVITE with 401 (WWW-Authenticate) or 407 (Proxy-Authenticate);
the request is sent again with the matching Authorization header.
"""

from __future__ import annotations

import hashlib
import re
import secrets


def parse_challenge(value: str) -> dict[str, str]:
    scheme, _, rest = value.strip().partition(" ")
    out = {"scheme": scheme}
    for m in re.finditer(r'(\w+)=("([^"]*)"|[^,\s]+)', rest):
        out[m.group(1).lower()] = m.group(3) if m.group(3) is not None else m.group(2)
    return out


def _md5(text: str) -> str:
    return hashlib.md5(text.encode()).hexdigest()


def answer(challenge: str, *, method: str, uri: str, username: str, password: str,
           cnonce: str | None = None, nc: int = 1) -> str:
    """The Authorization / Proxy-Authorization value for a challenge."""
    ch = parse_challenge(challenge)
    realm, nonce = ch.get("realm", ""), ch.get("nonce", "")
    ha1 = _md5(f"{username}:{realm}:{password}")
    ha2 = _md5(f"{method}:{uri}")
    qop = ch.get("qop", "")
    parts = [f'username="{username}"', f'realm="{realm}"', f'nonce="{nonce}"', f'uri="{uri}"']
    if "auth" in [q.strip() for q in qop.split(",")]:
        cnonce = cnonce or secrets.token_hex(8)
        ncs = f"{nc:08x}"
        resp = _md5(f"{ha1}:{nonce}:{ncs}:{cnonce}:auth:{ha2}")
        parts += [f'response="{resp}"', "qop=auth", f"nc={ncs}", f'cnonce="{cnonce}"']
    else:
        parts.append(f'response="{_md5(f"{ha1}:{nonce}:{ha2}")}"')
    parts.append("algorithm=MD5")
    if ch.get("opaque"):
        parts.append(f'opaque="{ch["opaque"]}"')
    return "Digest " + ", ".join(parts)


def check(authorization: str, *, method: str, password: str, realm: str, nonce: str) -> bool:
    """Server side (the simulator's SBC): does an Authorization header answer our challenge?"""
    a = parse_challenge(authorization)
    if a.get("realm") != realm or a.get("nonce") != nonce:
        return False
    ha1 = _md5(f"{a.get('username', '')}:{realm}:{password}")
    ha2 = _md5(f"{method}:{a.get('uri', '')}")
    if a.get("qop") == "auth":
        expect = _md5(f"{ha1}:{nonce}:{a.get('nc', '')}:{a.get('cnonce', '')}:auth:{ha2}")
    else:
        expect = _md5(f"{ha1}:{nonce}:{ha2}")
    return secrets.compare_digest(expect, a.get("response", ""))
