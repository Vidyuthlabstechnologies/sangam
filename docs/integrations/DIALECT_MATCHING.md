# Dialect matching

When a Sangam agent calls someone, it opens in the way people in that area talk, then listens to the person and matches how they actually speak. It works below the level of language: each language has several variants, each with its own slang, phrasing and accent.

| Language | Variants |
|---|---|
| Telugu | Telangana, Andhra (coastal), Rayalaseema |
| Hindi | Hyderabadi Dakhni, standard Hindi |
| Kannada | Bengaluru city, Old Mysore, North Karnataka, coastal (Mangaluru, Udupi) |
| Tamil | Chennai, Kongu (Coimbatore, Erode, Tiruppur), Madurai and south |
| English | Hyderabad IT-corridor English and Hinglish |

A call into Hyderabad's Old City opens in Dakhni, Kukatpally in Andhra-style Telugu, Kadapa in Rayalaseema Telugu, Hubballi in North Karnataka Kannada, Coimbatore in Kongu Tamil. Whatever the opening guess was, the person's own speech, and any language they ask for, wins: the agent is given every sibling variant of the language with its giveaway words, and switches to the one the caller uses.

Code: `backend/app/core/dialects/`, routes in `backend/app/api/dialects.py`, tests in `backend/tests/test_dialects.py`.

## The six layers, and where each lives

| Layer | What it does | Where |
|---|---|---|
| 1. Phone number | Landline STD codes (040 Hyderabad, 0870 Warangal, 0866 Vijayawada...) give an area. A mobile number gives nothing: the series maps only to a telecom circle, and the AP circle covers both states. A `circle` CSV column adds a weak hint. | `resolver.py` |
| 2. Pincode and address | Exact Hyderabad pincodes and locality names (Charminar, Tolichowki, KPHB, Gachibowli...) map to a mix of dialects. State-level pincode prefixes (50 Telangana, 51-53 Andhra) are the fallback. | `data/regions/telugu_states.json` |
| 3. Listen and adapt | The agent's prompt carries the cue words of every candidate dialect and the rule to mirror the caller after the first reply. After the call, the agent's own `caller_dialect` label (or our cue-word classifier on the original-language transcript) records what the person actually spoke. That becomes their opening dialect on the next call. | `prompt.py`, `classifier.py`, `tracking.py` |
| 4. Dialect packs | Each pack has tone, greetings, word choices, grammar habits, things to avoid, example exchanges, an AI-disclosing opener, and cue words. It is sent to the agent as variables. | `data/packs/*.json` |
| 5. Accent and voice | Each pack has rhythm notes (sent to the agent as part of its style), a recommended Bulbul v3 speaker and pace, and alternate voices to audition with `POST /dialects/{id}/preview?speaker=`. Samvaad sets one voice per language per agent, with no per-call override. So a different accent within one language needs a sibling agent: copy the agent in the Samvaad dashboard, give it the voice that suits the variant, bind it to the business, and list it on the main binding as `dialect_variants: {"hyd-dakhni": "<sibling app_id>"}`. Calls whose dialect has a sibling go out through it; everything else uses the main agent. | pack `prosody`/`tts`, `SamvaadAgentBinding.dialect_variants` |
| 6. Fine-tuning pipeline | Businesses that opt in (`PATCH /onboarding/business/me {"dialect_training_opt_in": true}`) contribute redacted conversations, with numbers, emails and names removed, labelled by dialect. `GET /dialects/corpus/export.jsonl` (admin) exports them as chat-format JSONL with the pack's style guide as the system message. Training a model is a later phase; the data collection runs now. | `tracking.py`, `DialectCorpusSample` |

## Order of precedence for the opening dialect

1. A `dialect` column in the upload, or a campaign `dialect_mode` set to a pack id.
2. What this person spoke on an earlier call to the same business (weight 3).
3. Exact pincode or locality name in the address (weight 2 each).
4. Landline STD code (weight 1), pincode state prefix (0.8), telecom circle (0.3).

The winner must hold at least 40% of the total score. Otherwise the agent opens neutral and decides from the caller's first reply. The contact's own `language` column restricts the choice to packs in that language. The business's own opening line always replaces the pack's opener. The AI disclosure variables are always applied last, so no dialect or CSV column can remove them.

## One-time setup in the Samvaad dashboard (per agent)

1. Turn on Hindi, Telugu and English for the agent (Settings, Conversation settings, Language personalisation).
2. Paste the block from `GET /dialects/agent-prompt` into the agent's prompt. It uses `{{dialect_name}}`, `{{dialect_style}}`, `{{dialect_options}}` and `{{dialect_rules}}`, and asks the agent to set `caller_dialect` at the end of the call.
3. Optionally pick the voices each pack recommends (Speaking, Per-language voices). Audition them with `POST /dialects/{id}/preview`.

Without step 2 the variables are sent but the agent ignores them. The opener and opening language still change per area.

## Upload columns the resolver reads

`pincode` (or `pin`, `zip`, `postal_code`), `address` / `area` / `locality` / `city` / `district`, `dialect`, `circle`. Every other column still goes to the agent as a variable, as before.

## Measuring it

`GET /dialects/stats?days=30` shows, for each opening dialect: calls, pickup rate, goals met, average talk time, and `prior_accuracy` (how often the opening guess matched what the caller spoke). Compare campaigns with `dialect_mode: "auto"` against `"off"` to see whether matching lifts conversion.

## Adding a city

1. Add packs in `backend/app/core/dialects/data/packs/` (copy one, keep the `AI` disclosure and `{business}` in both openers, fill `avoid`).
2. Add a region file in `data/regions/` with localities, pincodes, STD codes and weights.
3. Run `pytest tests/test_dialects.py`. `load_catalog()` refuses unknown pack ids, duplicate pincodes and openers without the disclosure.

## Respect rules (enforced by review, partly by code)

- Use local words lightly, the way a polite local person would on a business call. Never comic, never exaggerated, never comment on how someone speaks.
- Don't infer religion or community from an area. Greet neutrally and mirror the caller's greeting.
- Every pack lists what to avoid, and a test fails if a pack has no `avoid` list.

## Known limits

- The pincode and locality maps (`telugu_states.json`, `karnataka.json`, `tamil_nadu.json`) and the word lists are a first pass from general knowledge. Have native speakers from each region review them.
- Bulbul's voices each have a fixed accent; matching a sub-regional accent closely needs a fine-tuned TTS voice, which is the later phase the corpus prepares for.
- Samvaad's webhook transcript is often only an English rendering, which carries no dialect. The classifier then has nothing to read, and the agent's `caller_dialect` label is the signal. Calls opened in English are classified from the English text.
- Mid-call switching on phone calls is done by the agent itself, following its prompt. The server cannot change the prompt during a call. App voice sessions also send a live `{"type":"dialect"}` reading to the app.

## On our own call engine

Calls placed through our engine (`backend/call_engine/`) do not need the
Samvaad dashboard steps above: the backend plans each call
(`app/core/dialects/live.py`) and the engine follows the caller
(`agent_brain/dialect.py`). The contract is in `docs/contracts/AGENT_API.md`
("Dialect"). What differs from the Samvaad path:

- The area can choose the opening *language*, not just the dialect, among the
  languages the agent speaks, and only on a strong signal (pincode, address,
  landline code, number prefix or a learned prior; never the telecom circle
  alone), and never over the contact's own language or the business's own first
  line.
- The voice follows the dialect only when the business chose no voice or set
  `dialect_voice: match`, and only with Bulbul v4 Flash personas (v3 costs 50%
  more and is slower). A cloned voice is never swapped.
- Mid-call switches need strong evidence, because Saaras writes regional words
  in their standard form: a language switch needs a full sentence or two turns,
  Latin-letter text counts as Hindi only with two Hindi words and no words of
  the call's own dialects, and a dialect switch needs two turns of strong cue
  words well ahead of the current dialect.
- Each switch is logged on `agent_calls.dialect`; at the end of a phone call the
  last dialect switch labels the person's dialect log entry, so the next call to
  them starts there.

