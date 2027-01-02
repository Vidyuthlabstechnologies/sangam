"""Sarvam calls behind the voice API: speech recognition for the consent check,
Instant Voice Cloning for cloned voices, Bulbul v4 Flash for stock voices.

All three use the regular SARVAM_API_KEY. In fixture mode (no key, or
USE_FIXTURES=true) nothing leaves the process: transcripts come back empty,
cloning returns a fixture voice id and speech is a short silence.

Prices checked 26 Dec 2026 (pay as you go, before GST): Instant Voice Cloning
and Bulbul v4 Flash both Rs 2 per 1,000 characters; speech to text Rs 0.49 per
minute. Cloned audio carries Sarvam's watermark (POST /voices/watermark/detect).
"""
from __future__ import annotations

import base64
import logging
import os
import uuid
from typing import Optional

import httpx

from app.config import settings
from app.core.voices.audio import silent_wav
from app.core.voices.catalog import LANGUAGES, TTS_MODEL

logger = logging.getLogger("sangam.voices")

SARVAM_BASE = "https://api.sarvam.ai"
STT_MODEL = "saaras:v3"


class ProviderError(RuntimeError):
    def __init__(self, message: str, *, status: int = 502, user_message: Optional[str] = None):
        super().__init__(message)
        self.status = status
        # Safe to show the user; never includes the provider's raw response.
        self.user_message = user_message or "The voice service is not available right now. Try again in a few minutes."


def _api_key() -> str:
    return settings.sarvam_api_key or os.environ.get("SARVAM_API_KEY", "")


def fixture_mode() -> bool:
    return bool(settings.use_fixtures or not _api_key())


def _headers() -> dict[str, str]:
    return {"api-subscription-key": _api_key()}


def _error_text(resp: httpx.Response) -> str:
    try:
        body = resp.json()
        err = body.get("error") or body.get("detail") or body
        if isinstance(err, dict):
            reasons = err.get("failure_reasons") or []
            msg = err.get("message") or ""
            return "; ".join([msg, *map(str, reasons)]).strip("; ")
        return str(err)[:300]
    except Exception:
        return resp.text[:300]


async def transcribe(wav_bytes: bytes, language: str) -> str:
    if fixture_mode():
        return ""
    async with httpx.AsyncClient(timeout=60) as client:
        resp = await client.post(
            f"{SARVAM_BASE}/speech-to-text",
            headers=_headers(),
            files={"file": ("consent.wav", wav_bytes, "audio/wav")},
            data={"model": STT_MODEL, "mode": "transcribe", "language_code": LANGUAGES[language]},
        )
    if resp.status_code >= 400:
        raise ProviderError(f"Sarvam STT failed ({resp.status_code}): {_error_text(resp)}")
    return resp.json().get("transcript", "") or ""


async def create_voice(wav_bytes: bytes, *, name: str, language: str) -> str:
    """Save a cloned voice at Sarvam; returns its voice id (svc-...)."""
    if fixture_mode():
        return f"svc-fixture-{uuid.uuid4()}"
    async with httpx.AsyncClient(timeout=120) as client:
        resp = await client.post(
            f"{SARVAM_BASE}/voices/create",
            headers=_headers(),
            files={"file": ("sample.wav", wav_bytes, "audio/wav")},
            data={"name": name[:100], "language": LANGUAGES[language], "remove_background_noise": "true"},
        )
    if resp.status_code == 422:
        # The sample failed Sarvam's quality checks (noise, silence, clipping,
        # more than one speaker). Tell the user what to fix.
        detail = _error_text(resp)
        raise ProviderError(
            f"Sarvam rejected the sample: {detail}",
            status=422,
            user_message=(
                "The recording could not be used for a voice: " + detail
                + ". Record again in a quiet room, with only one person speaking."
            )[:300],
        )
    if resp.status_code == 403:
        raise ProviderError(
            f"Sarvam voice limit: {_error_text(resp)}",
            status=503,
            user_message="Voice cloning is at its limit for now. Contact support.",
        )
    if resp.status_code >= 400:
        raise ProviderError(f"Sarvam voice create failed ({resp.status_code}): {_error_text(resp)}")
    return resp.json()["data"]["voice_id"]


async def delete_voice(provider_voice_id: str) -> None:
    if fixture_mode() or not provider_voice_id:
        return
    async with httpx.AsyncClient(timeout=60) as client:
        resp = await client.delete(f"{SARVAM_BASE}/voices/delete/{provider_voice_id}", headers=_headers())
    if resp.status_code not in (200, 202, 204, 404):
        raise ProviderError(f"Sarvam voice delete failed ({resp.status_code}): {_error_text(resp)}")


async def speak_stock(speaker: str, text: str, language: str, sample_rate: int = 24000) -> bytes:
    if fixture_mode():
        return silent_wav(rate=sample_rate)
    async with httpx.AsyncClient(timeout=60) as client:
        resp = await client.post(
            f"{SARVAM_BASE}/text-to-speech",
            headers={**_headers(), "Content-Type": "application/json"},
            json={
                "text": text,
                "target_language_code": LANGUAGES[language],
                "speaker": speaker,
                "model": TTS_MODEL,
                "speech_sample_rate": sample_rate,
            },
        )
    if resp.status_code >= 400:
        raise ProviderError(f"Sarvam TTS failed ({resp.status_code}): {_error_text(resp)}")
    audios = resp.json().get("audios") or [""]
    return base64.b64decode(audios[0])


async def speak_clone(provider_voice_id: str, text: str, language: str, sample_rate: int = 24000) -> bytes:
    if fixture_mode():
        return silent_wav(rate=sample_rate)
    async with httpx.AsyncClient(timeout=60) as client:
        resp = await client.post(
            f"{SARVAM_BASE}/voices/clone",
            headers=_headers(),
            data={
                "voice_id": provider_voice_id,
                "text": text,
                "language_code": LANGUAGES[language],
                "output_audio_codec": "wav",
                "speech_sample_rate": str(sample_rate),
            },
        )
    if resp.status_code >= 400:
        raise ProviderError(f"Sarvam voice clone speech failed ({resp.status_code}): {_error_text(resp)}")
    body = resp.json()
    return base64.b64decode(body.get("audio_b64") or body.get("audio") or "")
