# Phone agent proof: AI on the business's own number, running on the phone

A standalone proof, kept apart from the main Sangamitra app, that an AI
receptionist can answer calls **on a business's existing SIM number** with the
**agent living on the business's phone**: no phone line provider, no new
number, no sign-up, no API key.

Two parts:

| Part | Folder | What it proves |
|---|---|---|
| Phone agent test app | `android/` | The phone itself can hear (Telugu, Hindi), think and speak fast enough for a call, and how hot and full it gets doing it. |
| Call box firmware | `callbox-firmware/` | An original ESP32 (~Rs 500) can sit between the SIM call and the app as a Bluetooth headset, since Android gives no app access to call audio. |

Fallback when the phone is too slow: `docs/fallback-cloud-brain.md` (same box,
own SIM, thinking on Sangam's call engine).

## How the agent works on the phone

| Step | Engine | Size | Runs on |
|---|---|---|---|
| Hear | AI4Bharat IndicConformer, per-language int8 ONNX pack ([nmukthap/vertexvoice-indic](https://huggingface.co/nmukthap/vertexvoice-indic), Apache-2.0), ONNX Runtime | 137 MB per language | CPU |
| Think | Gemma 4 E2B Q4_0 ([ggml-org](https://huggingface.co/ggml-org/gemma-4-E2B-it-GGUF), Apache-2.0) or Gemma 3 1B Q4_0 (faster, weaker), llama.cpp built into the app | 2.8 GB / 0.7 GB | CPU (ARMv8.2 dot product) |
| Speak | the phone's own text-to-speech (Google) with the Telugu and Hindi voices installed for offline use | voice packs | system |

Models download once inside the app from public pages, then everything works
in flight mode. The agent starts speaking its first sentence while it is
still writing the rest; a second turn in the same call reuses the cached
prompt (checked: 103 of 118 tokens reused).

## Install and run the test (OPPO F33 Pro or any arm64 Android 10+)

1. Install `SangamPhoneAgent-*.apk` (project files `phone-agent/`, or the
   "Phone agent proof" GitHub Actions run, artifact `phone-agent-apk`). Allow
   installing from this source when asked. It installs next to Sangamitra.
2. **Setup** tab, on Wi-Fi: download Telugu and Hindi hearing (137 MB each) and
   Gemma 4 E2B (2.8 GB). Optionally Gemma 3 1B (0.7 GB) to compare.
3. Still in Setup, check "Speaking". If a language says "works only online",
   tap **Open voice settings** > Speech services by Google > Install voice data,
   and download Telugu and Hindi.
4. ColorOS: Settings > Apps > Sangam Phone Agent > Battery: allow background
   activity / no optimisation, so the test is not paused.
5. **Test** tab: tick Telugu and Hindi, heat test 10 min, unplug the charger,
   tap **Start test** (about 15 minutes). Then **Send results** and paste them
   in the project thread. The text file is also saved in the app's folder
   `Android/data/com.mldynamic.sangamitra.phoneagent/files/reports/`.
6. **Talk** tab: speak to the agent like a caller, try flight mode.

What the results show: reply time after the caller stops talking (hearing +
thinking to the first sentence + voice), thinking speed (tokens per second),
how many letters the hearing got wrong, peak app memory and free RAM, battery
and CPU temperature and Android's thermal state over the heat test, and any
numbers the agent said that are not in the business facts.

## The owner's own voice

Instead of the phone's built-in voice, the business can answer in the owner's
own voice: trained once from about 15 minutes of the owner's consented
recordings, then run on the phone offline (a 30 M-parameter Piper voice plus
espeak-ng for Telugu and Hindi pronunciation). Import it under Setup, "3b".
How to train one: [voice-training/README.md](voice-training/README.md).

## With the call box

See `callbox-firmware/README.md` for what to buy (~Rs 700), flashing from a
browser, pairing, and the first test call. Calls to anyone other than your own
second phone need their consent first.

## Build

```
cd phone-agent/android
./gradlew :core:test :app:assembleRelease      # needs Android SDK 35, NDK 28.2, CMake 3.22.1
```

The release build is signed with the debug key (it is a test build) and
compiles llama.cpp from the pinned llama-cpp-python 0.3.38 source package on
PyPI. `:core` holds the plain-Kotlin parts (speech features, CTC decoding,
prompt formats, call box protocol, resampling, end-of-speech detection) with
tests; `PHONE_AGENT_MODELS=<dir with te/ and hi/>` also runs the real
Telugu speech model in a test.
