# Owner voice: train once, speak offline on the phone

The business owner records their voice once (with consent). A small voice
model is trained from those recordings once, in the cloud, and the phone app
downloads it and speaks every call in it with no internet.

## Why this route

| | Clone on the phone | Train once, run small on the phone (chosen) |
|---|---|---|
| Model on the phone | 0.1-2.5 B parameters (Pocket TTS, IndicF5, Maya 2) | 30 M parameters (Piper / VITS, 61-77 MB) |
| Speed on a budget phone | IndicF5 41x slower than real time, DhVaani 8x (VoiceTwin, Snapdragon 7 Gen 4). Maya 2 needs a data-centre GPU | Expected well under real time (Piper medium is built for Raspberry Pi class CPUs). To be measured on the OPPO |
| Telugu + Hindi | Few open models, mostly non-commercial weights | Yes, through espeak-ng |
| Owner effort | 10 s sample | About 15 minutes of reading prompts |
| Licence | IndicF5/ZipVoice/DhVaani non-commercial; Maya 2 Apache-2.0 | Base voice CC BY-SA 4.0; espeak-ng GPL-3.0 (see below) |

Sarvam's terms (section 10.5(a)) forbid using any Sarvam output to train
another model, so Sarvam's cloned voice cannot be the training data. The
training data is the owner's own recordings.

## Pieces

- `prepare_recordings.py`: the owner's session (one take per prompt, first
  take = consent script) to `wav/` + `metadata.csv`.
- `train_owner_voice.sh`: fine-tunes Piper's Telugu 39-speaker voice
  (`te_IN-google-medium`, OpenSLR 66, CC BY-SA 4.0) on those recordings and
  exports `<name>.onnx` + `<name>.onnx.json`. Hindi starts from the same base.
- `patches/monotonic_align_core.py`: the piper-tts 1.9.2 wheel ships without
  its compiled alignment module; this numba port replaces it.

Training needs `pip install "piper-tts[train]==1.9.2" "torch==2.8.*" numba`
(torch 2.9+ removed `torch.jit.script`, which piper-tts 1.9.2 still uses).

## On the phone

The test app (`../android`) has "3b. The owner's own voice" in Setup: import
the `.onnx` and `.onnx.json` for a language and the business answers in that
voice, in Talk, Call box and the Test report. The phone runs espeak-ng 1.52
(built from Debian's source) for pronunciation. Piper's newer espeak-ng adds a
glide in a few places; `core/PiperText.kt` adds it back, and a test checks
205 Telugu and Hindi sentences against Piper itself (202 identical, 3 off by
one glide).

## Licences to decide on

- espeak-ng is GPL-3.0-or-later. It is linked into the test app, which is
  open source in this public repo, so that is fine here. For a closed-source
  app, the pronunciation step needs a replacement (Telugu and Hindi spelling is
  close to sound, so a small rule-based converter is realistic) or the voice
  part ships as its own open-source app.
- The base voice data is CC BY-SA 4.0: credit OpenSLR 66 / Google, and treat
  owner voices as adaptations under the same licence.
- Consent: same design as the main app's cloning (script with business name
  and code words, kept as the record; revoking deletes the recordings and the
  trained files).
