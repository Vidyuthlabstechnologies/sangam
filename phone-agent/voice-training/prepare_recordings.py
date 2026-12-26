"""Turns the owner's recording session into Piper training data.

    python prepare_recordings.py <session_dir> <out_dir>

<session_dir> holds one audio file per prompt (any format ffmpeg reads) and
prompts.tsv ("file<TAB>sentence"), as the recording screen saves them. Each
take is converted to 22,050 Hz mono 16-bit WAV, checked for clipping and
length, and listed in <out_dir>/metadata.csv as "file|owner|sentence".

The first take must be the consent script (see docs/integrations/VOICES.md in
the main app): it is kept as the consent record and left out of training.
"""
import csv
import subprocess
import sys
from pathlib import Path

import numpy as np
import soundfile as sf

MIN_S, MAX_S = 1.0, 15.0


def main(session: Path, out: Path) -> None:
    (out / "wav").mkdir(parents=True, exist_ok=True)
    rows, total, skipped = [], 0.0, []
    with open(session / "prompts.tsv", encoding="utf-8") as f:
        prompts = [r for r in csv.reader(f, delimiter="\t") if len(r) >= 2]
    for i, (name, text) in enumerate(prompts):
        if i == 0:
            continue  # consent take
        src = session / name
        dst = out / "wav" / f"{Path(name).stem}.wav"
        subprocess.run(
            ["ffmpeg", "-loglevel", "error", "-y", "-i", str(src), "-ac", "1", "-ar", "22050", "-sample_fmt", "s16", str(dst)],
            check=True,
        )
        audio, sr = sf.read(dst, dtype="float32")
        dur = len(audio) / sr
        peak = float(np.max(np.abs(audio))) if len(audio) else 0.0
        if not (MIN_S <= dur <= MAX_S) or peak >= 0.999 or peak < 0.05:
            skipped.append(f"{name}: {dur:.1f} s, peak {peak:.2f}")
            dst.unlink()
            continue
        text = " ".join(text.replace("|", " ").split())
        rows.append(f"{dst.stem}|owner|{text}")
        total += dur
    (out / "metadata.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")
    print(f"{len(rows)} takes, {total / 60:.1f} min of speech")
    for s in skipped:
        print("skipped", s)
    if total < 10 * 60:
        print("WARNING: under 10 minutes; the voice will sound less like the owner.")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
