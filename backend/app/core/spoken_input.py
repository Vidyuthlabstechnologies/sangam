"""What the owner said, as text.

The app records 16-bit WAV. Sarvam's quick speech-to-text takes at most 30
seconds, so longer recordings are cut into pieces at a quiet moment and joined
again.
"""
from __future__ import annotations

import array
import asyncio
import io
import sys
import wave

from app.core.sarvam import SarvamAI

CHUNK_SECONDS = 29
# Where to look for a pause before the hard limit, and how fine.
PAUSE_SEARCH_SECONDS = 4
PAUSE_STEP_SECONDS = 0.1
MAX_SECONDS = 300
MAX_BYTES = 12 * 1024 * 1024
PARALLEL = 4


def _is_wav(data: bytes) -> bool:
    return data[:4] == b"RIFF" and data[8:12] == b"WAVE"


def _quietest_cut(frames: bytes, width: int, channels: int, rate: int, limit: int) -> int:
    """A frame index at or before `limit` where the recording is quietest."""
    if width != 2:
        return limit
    step = max(1, int(rate * PAUSE_STEP_SECONDS))
    start = max(step, limit - PAUSE_SEARCH_SECONDS * rate)
    best, best_energy = limit, None
    for at in range(start, limit - step + 1, step):
        samples = array.array("h", frames[at * width * channels:(at + step) * width * channels])
        if sys.byteorder == "big":
            samples.byteswap()
        energy = sum(abs(s) for s in samples)
        if best_energy is None or energy < best_energy:
            best, best_energy = at + step // 2, energy
    return best


def split_wav(data: bytes) -> list[bytes]:
    """`data` as WAV pieces short enough for one request. Raises ValueError."""
    try:
        with wave.open(io.BytesIO(data)) as source:
            channels, width, rate = source.getnchannels(), source.getsampwidth(), source.getframerate()
            frames = source.readframes(source.getnframes())
    except (wave.Error, EOFError) as exc:
        raise ValueError("That recording could not be read. Record it again.") from exc
    frame = width * channels
    total = len(frames) // frame if frame else 0
    if not rate or not total:
        raise ValueError("The recording is empty.")
    if total > MAX_SECONDS * rate:
        raise ValueError(f"Keep the recording under {MAX_SECONDS // 60} minutes.")
    if total <= CHUNK_SECONDS * rate:
        return [data]
    pieces: list[bytes] = []
    at = 0
    while at < total:
        left = total - at
        cut = left
        if left > CHUNK_SECONDS * rate:
            cut = _quietest_cut(frames[at * frame:], width, channels, rate, CHUNK_SECONDS * rate)
        out = io.BytesIO()
        with wave.open(out, "wb") as piece:
            piece.setnchannels(channels)
            piece.setsampwidth(width)
            piece.setframerate(rate)
            piece.writeframes(frames[at * frame:(at + cut) * frame])
        pieces.append(out.getvalue())
        at += cut
    return pieces


async def transcribe(audio: bytes, filename: str, language_code: str = "unknown") -> tuple[str, str]:
    """(text, language code such as "hi-IN") for one recording. Raises ValueError."""
    if not audio:
        raise ValueError("The recording is empty.")
    if len(audio) > MAX_BYTES:
        raise ValueError("That recording is too large.")
    pieces = split_wav(audio) if _is_wav(audio) else [audio]
    name = "speech.wav" if _is_wav(audio) else (filename or "speech.wav")
    sarvam = SarvamAI()
    slots = asyncio.Semaphore(PARALLEL)

    async def one(piece: bytes):
        async with slots:
            return await sarvam.speech_to_text(piece, filename=name, language_code=language_code)

    results = await asyncio.gather(*(one(p) for p in pieces))
    text = " ".join(r.transcript.strip() for r in results if r.transcript.strip())
    if not text:
        raise ValueError("We could not hear any words. Record it again.")
    return text, results[0].language_code
