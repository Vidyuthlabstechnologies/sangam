"""Turn an uploaded voice sample into WAV and cut pieces from it.

With ffmpeg on the PATH (the backend image installs it) any common format the
phone records works: m4a/AAC, Opus/Ogg, MP3, WAV. Without it only PCM WAV is
accepted, which keeps tests and bare local runs free of system packages.
"""
from __future__ import annotations

import asyncio
import io
import shutil
import wave

MIN_SAMPLE_SECONDS = 20.0
MAX_SAMPLE_SECONDS = 180.0
MAX_UPLOAD_BYTES = 25 * 1024 * 1024
_RATE = 24000


class AudioError(ValueError):
    """The upload is not usable audio; the message is safe to show the user."""


def _ffmpeg_to_wav(data: bytes) -> bytes:
    import subprocess

    proc = subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-i", "pipe:0",
            # Raw PCM, not WAV: ffmpeg cannot seek back on a pipe to write the
            # WAV sizes, so its header would claim a near-infinite length.
            "-ac", "1", "-ar", str(_RATE), "-f", "s16le", "pipe:1",
        ],
        input=data,
        capture_output=True,
        timeout=60,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout:
        raise AudioError("Could not read the recording. Record again in the app and upload the file as it is.")
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(_RATE)
        w.writeframes(proc.stdout)
    return out.getvalue()


def wav_seconds(wav_bytes: bytes) -> float:
    try:
        with wave.open(io.BytesIO(wav_bytes)) as w:
            return w.getnframes() / float(w.getframerate() or 1)
    except (wave.Error, EOFError) as e:
        raise AudioError("Upload a WAV file, or record the sample in the app.") from e


def head_wav(wav_bytes: bytes, seconds: float) -> bytes:
    """The first `seconds` of a WAV file, as its own WAV file."""
    with wave.open(io.BytesIO(wav_bytes)) as src:
        params = src.getparams()
        frames = src.readframes(int(seconds * src.getframerate()))
    out = io.BytesIO()
    with wave.open(out, "wb") as dst:
        dst.setparams(params)
        dst.writeframes(frames)
    return out.getvalue()


def _to_wav_sync(data: bytes) -> bytes:
    if not data:
        raise AudioError("The recording is empty.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise AudioError("The recording is too large. Keep it under 3 minutes.")
    if shutil.which("ffmpeg"):
        return _ffmpeg_to_wav(data)
    wav_seconds(data)  # raises AudioError if it is not a WAV file we can read
    return data


async def to_wav(data: bytes) -> tuple[bytes, float]:
    """Return (wav_bytes, seconds), or raise AudioError with a message for the user."""
    wav_bytes = await asyncio.to_thread(_to_wav_sync, data)
    seconds = wav_seconds(wav_bytes)
    if seconds < MIN_SAMPLE_SECONDS:
        raise AudioError(
            f"The recording is {seconds:.0f} seconds. Read the consent text, then keep talking "
            f"until it is at least {MIN_SAMPLE_SECONDS:.0f} seconds."
        )
    if seconds > MAX_SAMPLE_SECONDS:
        raise AudioError("The recording is longer than 3 minutes. Record a shorter one.")
    return wav_bytes, seconds


def silent_wav(seconds: float = 0.5, rate: int = 24000) -> bytes:
    """A short silent WAV: what previews return in fixture mode."""
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(seconds * rate))
    return out.getvalue()
