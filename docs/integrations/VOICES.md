# Voices and consented voice cloning

Backend: `backend/app/api/voices.py`, `backend/app/core/voices/`, tables
`voice_clones` and `voice_consent_challenges`. Every route needs the usual
bearer token and goes through `resolve_tenant` (optional `tenant_id`; default
is the caller's own business).

## Voice ids

An agent stores one `voice_id`:

| id | what it is | how the call engine speaks it |
|---|---|---|
| `bulbul:<speaker>` | Stock Bulbul v4 Flash persona, e.g. `bulbul:kavitha_te_conversation` | Sarvam TTS, `model=bulbul:v4-flash`, `speaker=<speaker>` |
| `clone:<uuid>` | A business's cloned voice | Sarvam Instant Voice Cloning with the row's `provider_voice_id` (`svc-...`): `POST /voices/clone/stream` or WS `/voices/clone/ws` |

`app.api.voices.resolve_voice(session, tenant_id, voice_id)` returns
`{"engine": "bulbul", "model", "speaker", "language"}` or
`{"engine": "sarvam_ivc", "provider_voice_id", "language"}`, and raises
`LookupError` for an unknown, revoked or other business's voice (fall back to
the language's default stock voice, never to another business's clone).

## Routes

```
GET    /voices?language=te                  -> [Voice]
POST   /voices/consent-script               {language, speaker_name}
                                            -> {challenge_id, language, text, continue_text,
                                                expires_at, min_seconds: 20, max_seconds: 180, instructions}
POST   /voices/clone                        multipart: name, language, challenge_id, consent="true",
                                                       audio (one take), speaker_is_owner?, gender?
                                            -> 201 Voice {status: "ready"}
POST   /voices/preview                      {voice_id, text (<=300 chars), language} -> audio/wav (24 kHz)
DELETE /voices/{voice_id}                   -> 204 (cloned voices only; stock -> 403)

Voice = {id, name, language, gender, description, kind ("stock"|"cloned"),
         status ("ready"|"processing"|"failed"), preview_url (null; use POST /voices/preview),
         speaker_name, created_at}
```

Cloned voices are listed for every language: one clone speaks all 12
(te hi en kn ta ml mr gu bn pa od as).

Errors carry a user-ready `detail`: 422 consent not heard / recording too
short, long or unreadable / Sarvam quality check failed (noise, silence, two
speakers); 409 script already used or 5 cloned voices already; 410 script
expired; 429 too many tries; 502/503 voice service down.

## Consent flow (what the app must do)

1. Ask for the speaker's name and language, call `POST /voices/consent-script`.
2. Show `text` (with its two code words) and then `continue_text`.
3. Record **one continuous take**: the speaker reads `text`, then keeps
   talking naturally for at least 20 seconds (`continue_text` is fine). Quiet
   room, one speaker. Any format the phone records works (m4a, opus, mp3, wav).
4. Show a checkbox: "I confirm the person speaking agreed to have their voice
   cloned for this business's AI calls." Send it as `consent=true`.
5. Upload with `POST /voices/clone`. Takes about 10 seconds.

The server transcribes the first 25 seconds and requires both code words and
a broad match of the script. Scripts expire after 15 minutes and work once.
Because consent and sample are one take and Sarvam rejects multi-speaker
clips, the voice that consented is the voice cloned. An existing recording of
someone (film, speech, voice note) cannot contain this business's name and
today's code words, so it fails.

Kept as evidence: script, transcript, score, SHA-256 of the upload, seconds,
who and when. The audio is kept in the S3 bucket (if configured) only while
the voice exists; `DELETE` removes it at Sarvam and in the bucket. Agents
still open every call by saying they are an AI assistant, cloned voice or not.

## Cost and speed (measured 26 Dec 2026)

* Sarvam Instant Voice Cloning: Rs 2 per 1,000 characters (same as Bulbul v4
  Flash). Creating a voice ~5-6 s. Speech with a saved voice: first audio
  1.2-1.7 s over HTTP streaming at 8 kHz (inline reference clip: 2.5-3.2 s, so
  always save the voice). Output carries Sarvam's watermark.
* Starter tier allows 50 saved voices per Sarvam organisation in total, so the
  per-business limit is 5 (`VOICE_CLONE_LIMIT_PER_TENANT`).
