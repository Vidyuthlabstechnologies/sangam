#!/usr/bin/env bash
# Trains one owner voice (one language) and exports the two files the phone
# app imports: <name>.onnx and <name>.onnx.json.
#
#   ./train_owner_voice.sh <recordings_dir> <te|hi> <name> [epochs]
#
# <recordings_dir> holds wav/ and metadata.csv ("file|owner|sentence" per
# line), as prepare_recordings.py writes them from the owner's consented
# session. Runs on a GPU if there is one, else on the CPU (measured: about
# 100 s per epoch of 13 minutes of audio on 4 cores, so a smoke test only).
set -euo pipefail
REC=$(realpath "$1"); LANG_CODE=$2; NAME=$3; EPOCHS=${4:-2000}
HERE=$(cd "$(dirname "$0")" && pwd)
WORK=${WORK:-$HERE/work}; mkdir -p "$WORK/base" "$WORK/$NAME"
PY=${PY:-python3}

# Base voice: Piper's Telugu "google" voice (39 speakers, OpenSLR 66, CC BY-SA 4.0).
# Hindi starts from it too: both languages share espeak-ng's IPA symbols.
BASE_URL="https://huggingface.co/datasets/rhasspy/piper-checkpoints/resolve/main/te/te_IN/google/medium/epoch%3D919-step%3D239200.ckpt"
BASE_SHA256="6783daf4fb558f2c423eaec50725661ad33e2f1bed52f0ddfdf252bd1e8afaec"
BASE="$WORK/base/te_google.ckpt"
[ -f "$BASE" ] || curl -fL -o "$BASE" "$BASE_URL"
[ -z "$BASE_SHA256" ] || echo "$BASE_SHA256  $BASE" | sha256sum -c -

# piper-tts 1.9.2 wheels ship without the compiled monotonic alignment
# module; drop in the numba port next to it.
MA=$($PY -c "import piper_tts.train.vits.monotonic_align as m, os; print(os.path.dirname(m.__file__))")
mkdir -p "$MA/monotonic_align"
[ -f "$MA/monotonic_align/core.py" ] || { touch "$MA/monotonic_align/__init__.py"; cp "$HERE/patches/monotonic_align_core.py" "$MA/monotonic_align/core.py"; }

ACCEL=cpu; $PY -c "import torch,sys; sys.exit(0 if torch.cuda.is_available() else 1)" && ACCEL=gpu
BATCH=8; [ "$ACCEL" = gpu ] && BATCH=16

# The base checkpoint ends at epoch 919; Lightning resumes from there.
$PY -m piper_tts.train fit \
  --data.voice_name "$NAME" --data.csv_path "$REC/metadata.csv" --data.audio_dir "$REC/wav" \
  --data.espeak_voice "$LANG_CODE" --data.cache_dir "$WORK/$NAME/cache" \
  --data.config_path "$WORK/$NAME/config.json" \
  --data.batch_size $BATCH --data.num_workers 2 --data.validation_split 0.05 --data.num_test_examples 2 \
  --model.sample_rate 22050 \
  --trainer.accelerator $ACCEL --trainer.devices 1 --trainer.max_epochs $((919 + EPOCHS)) \
  --trainer.check_val_every_n_epoch 50 --trainer.default_root_dir "$WORK/$NAME/run" \
  --ckpt_path "$BASE"

CKPT=$(ls -t "$WORK/$NAME"/run/lightning_logs/*/checkpoints/last.ckpt | head -1)
OUT="$WORK/$NAME/out"; mkdir -p "$OUT"
$PY -m piper_tts.train.export_onnx --checkpoint "$CKPT" --output-file "$OUT/$NAME.onnx"
# Piper's own defaults for these voices (the training config carries VITS's).
$PY - "$WORK/$NAME/config.json" "$OUT/$NAME.onnx.json" "$NAME" <<'EOF'
import json, sys
c = json.load(open(sys.argv[1]))
c["inference"] = {"noise_scale": 0.5, "length_scale": 1.0, "noise_w": 0.333}
c["dataset"] = sys.argv[3]
c["default_speaker_id"] = c.get("speaker_id_map", {}).get("owner", 0)
json.dump(c, open(sys.argv[2], "w"), ensure_ascii=False, indent=2)
EOF
echo "Done: $OUT/$NAME.onnx and $OUT/$NAME.onnx.json"
