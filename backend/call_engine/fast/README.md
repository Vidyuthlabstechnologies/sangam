# Fast replies, lower cost (call_engine/fast)

What a caller waits for, from the moment they stop talking to the first sound
of the reply, and what we did about each part of it. Every change has an env
var to switch it back (`fast/tuning.py`) and was kept only if the benchmark
showed it faster with no more callers cut off.

## How it is measured

`fast/latbench.py` times each reply the way the public phone benchmark
(openbenchmarks.com, "voice agent end-to-end latency", real PSTN calls)
does: from the end of the caller's speech to the first audible sound of the
reply, on one clock. It plays a scripted Hindi caller (8 lines, 3 of them
with a 0.7 s pause in the middle, "Achha ... aur loan milega kya?") into the
same Plivo media socket a real call uses, with real Sarvam hearing, thinking
and speaking. A reply that starts inside the caller's pause counts as a
cut-off. Each call costs about Rs 2.5 of Sarvam usage.

```bash
cd backend
SARVAM_API_KEY=... python -m call_engine.fast.latbench --calls 3 --out /tmp/lat
```

Inside the engine, `fast/latency.py` logs every turn's wait split into
endpointing wait, transcription, turn detection, LLM, sentence aggregation
and speech synthesis (Pipecat's UserBotLatencyObserver), on live calls too.

## Results (26 Dec 2026, measured from a test server in Iowa, USA)

| | Before | After |
|---|---|---|
| Median wait, caller stops to first sound | 1.81 s | **1.39 s** |
| 95th percentile | 3.30 s | **2.09 s** |
| Callers cut off in a mid-line pause | 0 of 6 | 0 of 9 |
| First sound after pickup (median) | 1.83 s | 1.11 s |
| Cost per talk minute (Plivo + Sarvam) | Rs 1.97 | **Rs 1.67** |
| Speech recognition per call (1.7 to 2.1 min) | Rs 0.96 | Rs 0.15 |

Before: 2 calls, 16 replies. After: 3 calls, 24 replies.

The test server is about 0.24 s round trip from Sarvam (through a proxy), and
transcription, the LLM and speech synthesis each pay at least one round
trip per turn. From Mumbai that is a few milliseconds, so the engine's own
wait should drop to about 0.6 s and, with the phone leg added, roughly 0.7 to
0.9 s at the caller's ear. **That is an estimate until it is measured**:
`deploy/cloudrun/run-latbench.ps1` runs the same benchmark as a Cloud Run job
in asia-south1, and a real Plivo call is the final check.

Public figures for comparison (openbenchmarks.com, caller-side, real phone
calls, 2026): Telnyx 1.30 s median / 1.86 s p95, ElevenLabs 1.42 / 1.77,
Bland 1.52 / 2.25, Vapi 1.56 / 2.01, Retell 1.74 / 2.26. Those include the
phone network; ours above do not, so they are not yet a like-for-like win.

## What changed

1. **Turn end after 0.2 s of silence, not 0.5 s** (`CALL_FAST_VAD_STOP_SECS`).
   Smart Turn v3 decides whether the caller finished; 0.2 s is what it is
   built for.
2. **Saaras v4 on Sarvam's realtime socket, with our VAD marking each
   utterance** (`CALL_FAST_STT=realtime`). The older socket split
   "Haan. Boliye." into two transcripts and the second one restarted the
   turn (a 3.3 s reply).
3. **Speech recognition only while the caller talks** (`CALL_FAST_STT_GATE`).
   Sarvam bills per second of audio sent; we now send each utterance plus
   0.6 s of lead-in, not the whole call. Rs 0.96 to 0.15 a call.
4. **A word check on the end of the turn** (`fast/endpoint.py`,
   `fast/words.py`, `CALL_FAST_WORD_END`). Smart Turn often calls a finished
   Hindi line ("Haan, boliye.") unfinished and waits 3 s. Hindi is
   verb-final, so a clear last word (verb, auxiliary, polite imperative,
   question mark, "dhanyavaad") ends the turn when the transcript lands;
   anything else waits at most 1.2 s (`CALL_FAST_MAX_WAIT_SECS`), not 3 s.
   A lone "haan" or "achha" never ends a turn by itself.
5. **No silence before the reply** (`CALL_FAST_TRIM_LEAD`). Bulbul starts
   each reply with about 0.16 s of silence; it is cut (at most 0.3 s).
6. **Warm AI connection** (`CALL_FAST_WARM_LLM`). The first LLM request of a
   call paid the TLS handshake and an uncached prompt (1.1 s instead of
   0.35 s); a one-token request while the opening line plays fixes it for
   about Rs 0.003.
7. **Opening line from cached audio** (`fast/fixed_lines.py`,
   `CALL_FAST_CACHE_LINES`, `CALL_FAST_LINE_CACHE_DIR`). The line is the same
   on every call of an agent; the first call speaks it live and stores its
   audio, later calls play it at once and are not billed for it again (Rs
   0.15 to 0.30 a call).

## Where we do not win yet

- **Speech synthesis is 70% of the bill** (about Rs 1.15 of Rs 1.67 a
  minute). Bulbul v4 Flash is Rs 2 per 1,000 characters; only shorter
  replies or our own TTS on a GPU (break-even about 1.3 lakh minutes a
  month, see project notes) move it.
- **A long first sentence** takes Bulbul 0.6 to 1.0 s to start instead of
  0.35 s. Splitting the first sentence at a comma for speech (ReplyGuard in
  bot.py) is the next step.
- **Only Hindi has the word check.** Other languages get the question-mark
  rule and the 1.2 s cap. Telugu and Tamil word lists are next.
- When Smart Turn ends a turn early and the caller goes on, the cancelled LLM
  request drops its connection and the next one reconnects (0.7 s from the
  test server, a few ms in Mumbai).
- No instant "haan ji" acknowledgement is played. It would make the first
  sound faster but it is not the answer; if added, report it separately.
