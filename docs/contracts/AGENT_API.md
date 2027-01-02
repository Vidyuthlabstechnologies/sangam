# Agent, call and tool API contract

Owner: the AI brain thread. Other parts (call engine, connectors, web app,
mobile app, launch) build against this file. Change it only by PR, and say so
in the PR title, because several services read the same shapes.

Base: the main backend (FastAPI), no `/api/v1` prefix, like `/campaigns`.
JSON is snake_case. Lists are always sent, as `[]` when empty.

Two audiences:

| Routes | Who calls them | Auth |
|---|---|---|
| `/agents...` | web app, Android app | Firebase bearer token; tenant through `resolve_tenant` |
| `/internal/...` | call engine (`backend/call_engine/`, own Cloud Run service) | `X-Call-Engine-Secret: <CALL_ENGINE_SECRET>`; 503 when the backend has no secret set |

Call history routes (`GET /calls`, `GET /calls/{id}`, recordings), lines
(`/lines`) and `GET /internal/lines/by-number/{digits}` belong to the telephone
engine thread (PR #22). They read the `agent_calls` table described below.
Text tests are `agent_calls` rows with `channel: "text_test"`; leave them out
of call history.

Retention: `compliance.purge_expired` wipes `agent_calls` transcripts, outcomes,
full numbers and recording links after the business's retention period, and
`compliance.erase_number` wipes them for one person on request.

## Tables (backend/app/models/agent.py)

Created by `Base.metadata.create_all` at startup like every other table (the
repo has no Alembic chain). New nullable columns go in `_ensure_added_columns`
in `app/main.py`.

- `agents`: one row per agent. `id` is a UUID string, `String(36)`.
- `agent_calls`: one row per call or test conversation, any engine.
- `agent_tool_calls`: one row per tool the model asked for during a call,
  unique on `(call_id, name, args_hash)` so a retried tool call runs once.

## Agent

```json
{
  "id": "5a0c...-uuid",
  "tenant_id": "my-clinic",
  "name": "Front desk",
  "business_name": "Sri Eye Clinic",   // kept from step 1 of the builder
  "business_description": "The owner's own words about the business.", // used by POST /agents/{id}/redraft
  "template": "receptionist",          // receptionist | lead_qualifier | appointment | collections | survey | order_status | custom
  "direction": "inbound",              // inbound | outbound | both
  "language": "hi",                    // hi en te ta kn ml mr gu bn pa od
  "extra_languages": ["en"],           // may switch to these if the caller does
  "instructions": "What the agent does, in plain words.",
  "first_line": null,                  // outbound opening; null = default in the language. Must say it is an AI, or the disclosure is added in front.
  "greeting": null,                    // inbound opening; same rule
  "voice_id": "bulbul:kavya_hi_conversational", // "bulbul:<speaker>" or "clone:<uuid>" from GET /voices (voices thread, PR #28); checked with resolve_voice on save (422 if unknown, revoked or another business's); null = engine default. The AI disclosure stays in the opening line with a cloned voice too
  "voice_settings": {"pace": 1.0},     // pace 0.5-2.0 is the only setting the engine uses today; other keys are dropped
  "facts": [{"label": "Consultation fee", "value": "Rs 500"}],  // quoted word for word; the only prices/numbers the agent may say
  "knowledge": "Longer text: FAQs, policies, menu. Searched during calls.",
  "connectors": ["googlecalendar"],    // apps this agent may use (slugs from GET /connectors). [] = no app tools
  "transfer_number": "+919812345678",  // E.164; where "talk to a person" goes. null = offer a callback instead
  "handover_rules": "Hand over for complaints and anything about refunds.",
  "record_calls": false,
  "max_call_seconds": 300,
  "dialect_mode": "auto",              // auto | off | a dialect id from GET /dialects
  "dialect_voice": "auto",             // auto | match | keep (a cloned voice is always kept)
  "status": "draft",                   // draft | live | archived
  "version": 3,                        // bumps on every saved change
  "created_at": "2026-12-26T20:40:00",
  "updated_at": "2026-12-26T20:40:00"
}
```

## Public routes (web and mobile)

| Route | Body | Returns |
|---|---|---|
| `GET /agents/templates` | | `[Template]`: `{id, title, description, direction, instructions, outcome_fields, suggested_connectors}` |
| `GET /agents?tenant_id=&archived=` | | `[Agent]`; archived left out, or only archived with `archived=true` |
| `POST /agents` | Agent fields (`name`, `instructions` required) | `Agent`, 201; 402 `{detail: {code: "agent_limit", max_agents, message}}` when the plan's agent limit is reached and billing is enforced |
| `POST /agents/draft` | `{description, language, direction, template?, business_name?}` | unsaved `Agent` (no `id`): AI-written `instructions`, `first_line`/`greeting`, `facts` pulled from the description |
| `POST /agents/{id}/redraft` | `{description?, template?}` (both optional) | unsaved draft with the agent's `id`, written again from `description`, else the stored `business_description`, else `knowledge`. Saves nothing: PATCH the fields the owner keeps. 422 if there is no description |
| `POST /agents/{id}/restore` | | archived `Agent` back as `draft` (version + 1); publish again to take calls. Same 402 as create |
| `GET /agents/{id}` | | `Agent` |
| `PATCH /agents/{id}` | any Agent fields | `Agent` (version + 1) |
| `DELETE /agents/{id}` | | 204 (archives; call history stays) |
| `POST /agents/{id}/publish` | | `Agent` with `status: "live"` |
| `GET /agents/{id}/prompt` | | `{system_prompt, opening_line, tools}`: what the AI is told, for the "see how it thinks" view |
| `POST /agents/{id}/test/chat` | `{messages: [{role: "caller"\|"agent", text}], text}` | `{reply, tool_calls: [{name, arguments, result}], action: null\|"transfer"\|"end", call_id}` |
| `POST /agents/{id}/call-me` | `{phone}` | `{call_id}`; 503 until the call engine is configured. Follow it with `GET /calls/{call_id}` (telephone thread) |

The 3-step builder is: (1) describe the business (`POST /agents/draft`, or the
existing onboarding ingest routes), (2) pick job template, language and voice
(`PATCH`), (3) test by text (`/test/chat`), by voice in the app, or with
`call-me`, then `publish`.

Which number an agent answers on: `GET /lines` (telephone thread) returns each
line with its `agent_id`; filter by that. The Agent record does not carry lines.

Voices: the voices thread owns `GET /voices` and its shape; `voice_id` is
whatever id that route returns.

Apps: `Agent.connectors` picks the apps, and `/connectors/agents/{id}/actions`
picks the actions within them. Both must agree: a tool is offered only when its
app is in `Agent.connectors`, the action is enabled and the app is connected.

The in-app voice test (`WS /agents/{id}/test`, 16 kHz PCM16 both ways plus JSON
transcript frames, as in the mobile contract) runs the real call pipeline, so
it is served by the call engine, which loads the agent through the runtime
route below like any call.

## Internal routes (call engine)

### `GET /internal/agents/{agent_id}/runtime?direction=inbound|outbound&call_id=`

Everything the engine needs to run the call. The brain itself runs inside the
engine's pipeline; the backend is asked only for tools.

```json
{
  "agent_id": "5a0c...", "tenant_id": "my-clinic", "version": 3,
  "direction": "inbound",
  "language": "hi", "locale": "hi-IN", "extra_languages": ["en"],
  "system_prompt": "...style rules + business facts + instructions + handover rules...",
  "opening_line": "नमस्ते, ... मैं AI सहायक हूँ ... यह कॉल रिकॉर्ड हो रही है ...",
  // Resolved by the backend (resolve_voice), so the engine never reads the voices module.
  // bulbul: voice_id is the speaker, provider_voice_id null. sarvam_ivc: provider_voice_id "svc-...", tts_model "sarvam-ivc".
  // A voice revoked after saving falls back to the language's first stock voice (never another business's clone);
  // a language with no v4 voice gets {voice_id: null, tts_model: "bulbul:v3"} = engine default.
  "voice": {"engine": "bulbul", "voice_id": "kavya_hi_conversational", "provider_voice_id": null,
            "tts_model": "bulbul:v4-flash", "pace": 1.0, "language": "hi"},
  "llm": {"model": "sarvam-105b-conversations", "temperature": 0.3, "max_tokens": 300},
  "tools": [ {"type": "function", "function": {"name": "transfer_to_human", "description": "...", "parameters": {...}},
              "x_sangam": {"filler": "एक पल, मैं आपको जोड़ रही हूँ।", "timeout_s": 3, "kind": "builtin"}} ],
  "facts": [{"label": "Consultation fee", "value": "Rs 500"}],
  "handover_number": "+919812345678",
  "record_calls": true,
  "recording_notice": "यह कॉल रिकॉर्ड हो रही है।",
  "max_call_seconds": 300,
  "turn": {"max_words": 35, "max_sentences": 2}
}
```

`x_sangam` is ours, not OpenAI's: strip it before sending tools to the LLM.
`filler` is a line to speak while the tool runs; `timeout_s` is the most the
tool route will take.

Before a reply goes to TTS, run `agent_brain.guard.guard_reply(text, facts,
context)`: it shortens over-long turns and replaces any price or number that
is not in the facts, the knowledge found, the caller's words or a tool result
with a "let me confirm that" line. The function is pure Python and importable
by the engine (`backend/agent_brain/`, no `app.*` imports).

Before each caller turn goes to the LLM, add
`agent_brain.languages.reply_language_hint(caller_text, [language, *extra_languages])`
as a system message when it returns one: the model otherwise keeps answering
in the opening line's language. After the reply, run
`agent_brain.guard.safety_net(caller_text, tools_called)` and make any tool
calls it returns (a person asked for, or "don't call me", that the model did
not act on). When a tool result has `action` and the model said nothing in
that turn, speak the result's `say` (for `end_call` it is a goodbye, or the
do-not-call confirmation).

### `POST /internal/calls`

```json
{"agent_id": "5a0c...", "tenant_id": "my-clinic", "direction": "inbound",
 "from_number": "+919900000000", "to_number": "+918012345678",
 "engine": "own", "engine_call_id": "plivo-call-uuid",
 "campaign_contact_id": null, "channel": "phone"}
```

Returns `{"call_id": "...", "runtime": {...same as above...}}`, so a call needs
one round trip to start. Repeating the same `engine_call_id` returns the same
call.

`channel` is `phone`, `web_test` or `app_test`. `app_test` (the in-app voice
test) must also carry the app user's Firebase ID token as
`Authorization: Bearer`; the backend checks it and that the user owns the
agent's business: 401 without a valid token, 404 for another business's agent.
`direction` may be null (the agent's default).

Optional `"location": {"pincode", "address", "dialect"}` (a voice test's chosen
place). For a phone call the backend also reads the other person's number and,
for a campaign, the contact's row.

### Dialect (the caller's local way of speaking)

The runtime from `POST /internal/calls` is planned for the person on the line
(`app/core/dialects/live.py`): from their pincode, address, landline code or
number, and what earlier calls to them learned, the call may open in another of
the agent's languages (`language`, `extra_languages` change), the prompt gets a
"HOW TO SPEAK" part, an outbound call without its own first line opens with the
dialect's line (still says AI and names the business), and `voice` may be a
voice for that language. A cloned voice stays; only its `language` changes.

`runtime.dialect` (null when off):

```json
{"mode": "auto", "id": "andhra-telugu", "name": "Andhra Telugu", "language": "te",
 "confidence": 1.0, "sources": [{"source": "pincode", "value": "520001"}],
 "voice_policy": "match",                       // match | keep
 "area_pick": {"te": "andhra-telugu", "hi": "hyd-dakhni"},
 "candidates": [{"id", "name", "language", "style", "cues": {"strong": [], "weak": []}}],
 "voices": {"hi": {...voice block...}},          // only when voice_policy is match
 "switch_dialect": true}                         // false when the agent forces one dialect
```

The engine runs `agent_brain.dialect.LiveDialect` on each caller turn. It
moves to another language only after a full sentence (3+ words) or two turns
in it, and to another dialect of the same language only after two turns and
strong dialect words well ahead of the current one; then it changes the TTS
language (and the voice, for `match`), tells the model how to speak from then
on, and posts a `dialect` event. With more than one language the engine's
speech-to-text listens in auto-detect (`CALL_STT_AUTO_LANGUAGE=0` turns that
off). `GET /agents/{id}/prompt` and `POST /agents/{id}/test/chat` take the same
place (`?pincode=`, `"location"`) so an owner can try it.

### `POST /internal/calls/{call_id}/events`

One event or `{"events": [...]}`. Each event has `type` and `at` (seconds into
the call, optional):

| type | fields |
|---|---|
| `answered` | |
| `turn` | `role` (`caller`\|`agent`), `text` |
| `transfer` | `to`, `result` (`connected`\|`failed`\|`no_answer`) |
| `recording` | `url`, `seconds` |
| `dialect` | `kind` (`language`\|`dialect`), `from`, `to` (dialect ids or null), `from_language`, `language`, `confidence`, `reason` |
| `ended` | `billed_phone_seconds`, `hangup_cause`, `usage` `{stt_seconds, tts_chars, llm_in, llm_out, llm_cached}`, `cost_inr` `{phone, stt, tts, llm, total}` |

On `ended` the backend works out the outcome, saves the call, adds an opt-out
to the business's do-not-call list, and runs the connectors' after-call
actions. Returns `{"ok": true, "status": "..."}`.

### `POST /internal/calls/{call_id}/tools/{name}`

Body: `{"arguments": {...}, "tool_call_id": "..."}` (arguments as the LLM gave
them). Returns:

```json
{"status": "done", "say": "short line for the LLM to use", "data": {...}, "action": null}
```

`status`: `done` | `pending` (still running, `say` tells the caller what will
happen) | `failed` | `not_allowed`. `action`: `null` | `"transfer"` (with
`data.number`) | `"end"`. The engine does the phone part of `transfer` and
`end`; everything else is the backend's.

Built-in tools (defined in `backend/agent_brain/tools.py`):

| name | arguments | effect |
|---|---|---|
| `transfer_to_human` | `reason` | `action: "transfer"` to `transfer_number`; with none, `say` offers a callback and records `callback_requested` |
| `end_call` | `reason` | `action: "end"` |
| `record_outcome` | `summary`, `outcome`, `opt_out`, `callback_requested`, `callback_time`, `fields` (object) | merges into the call's outcome; `opt_out` adds the number to do-not-call |
| `search_knowledge` | `query` | top passages from the agent's knowledge and facts |

Connector tools (backend/app/core/connectors/, connectors thread, PR #24) are
merged into `tools` for the connectors the business enabled with an active
connection (`connector_tool_schemas(..., enabled_slugs=agent.connectors)`), and
run through the same route (`run_connector_tool(..., enabled_slugs=agent.connectors)`;
a tool not offered on this agent returns `not_allowed`). The caller's number is
passed from the `agent_calls` row as `call_context`, never from the model, so
a WhatsApp reply or order lookup reaches only the person on the line.

On `ended`, the backend calls `run_after_call_actions(..., enabled_slugs=agent.connectors)`
(connectors; skipped for an agent with no apps) and, for a
call with `campaign_contact_id`, `campaign_engine.on_engine_call_ended`
(telephone engine, PR #22) with `{status, transcript, final_vars,
billed_seconds}`. Both are looked up at run time, so either PR can merge first.

### Outcome (stored on `agent_calls.outcome`)

```json
{"summary": "Booked a 4 pm visit on Monday.", "outcome": "booked",
 "opt_out": false, "callback_requested": false, "callback_time": null,
 "fields": {"name": "Ravi", "requirement": "2BHK"},
 "transferred": false}
```

`outcome` is free text from the template's list (e.g. `booked`, `interested`,
`not_interested`, `paid`, `promised_to_pay`, `wrong_number`, `answered`).

## Settings

| Env var | Secret (prod / staging) | Required | Read by |
|---|---|---|---|
| `CALL_ENGINE_SECRET` | `sangam-call-engine-secret` / `sangam-staging-call-engine-secret` | for live calls | backend and call engine (same value) |
| `CALL_ENGINE_URL` | plain env | for `call-me` | backend |
| `AGENT_LLM_MODEL` | plain env, default `sarvam-105b-conversations` | no | backend (draft writer, text test) |

## A business's own number

| Route | Who | What |
|---|---|---|
| `GET /onboarding/phone` | app | `status` (`not_started`, `identity_check_pending`, `identity_check_failed`, `payment_needed`, `setting_up`, `ready`), `message`, `number` |
| `POST /onboarding/phone` | app | `{business_type?, email?}`; returns `verification_url`, the Vobiz identity check |
| `POST /onboarding/phone/retry` | app | a new identity check page |
| `GET /internal/phone-number?tenant_id=` | call engine | `{status: "none"}`, `{status: "blocked", reason}` or `{status: "ready", caller_id, auth_id, auth_token}` |

The number is rented only after the check has passed and a plan is paid. The
campaign tick re-reads checks still open, in case Vobiz's webhook is missed.

## Setting up by voice, and versions

`agents` is always what callers get. `agent_versions` keeps a full copy of each
version (unique on `(agent_id, number)`). A version with no `applied_at` is a
draft. Saved `PATCH` edits still reach callers at once, and are recorded so they
can be undone. `version` numbers only go up and may skip (drafts take numbers).

All bodies below are `multipart/form-data` (or form-encoded) with `audio` (16-bit
WAV from the app, up to 5 minutes; other formats up to 30 seconds) or `text`,
and `language` (`unknown` to detect).

| Route | Body | Returns |
|---|---|---|
| `POST /agents/setup` | words, `direction?`, `business_name?`, `template?`, `publish?` (default true) | `{agent, published, checks, transcript, timings_ms}`, 201. Live only if every check passes |
| `POST /agents/{id}/changes` | words | `{version, summary, used_ai, checks, ready, transcript, timings_ms}`, 201. A draft; builds on the newest unpublished draft |
| `GET /agents/{id}/versions` | | `[Version]`: `{number, source, note, said, live, current, draft, outdated, created_at, applied_at}` |
| `GET /agents/{id}/versions/{n}` | | `Version` plus `config` and `changes: [{field, before, after}]` against what is live |
| `POST /agents/{id}/versions/{n}/test/chat` | as `/test/chat` | as `/test/chat`, using that version |
| `POST /agents/{id}/versions/{n}/publish` | | `{agent, version}`. An earlier version is copied to a new number (go back). 409 if a draft is outdated; 422 `{detail: {message, checks}}` |
| `DELETE /agents/{id}/versions/{n}` | | 204; drafts only |

A check is `{id, ok, detail}`: `instructions`, `says_it_is_ai` (detail is the
opening line), `only_your_numbers` (no price or number the owner never gave) and
`test_conversation` (one text turn with app actions switched off).

## Signup details and handover

| Route | Body | Returns |
|---|---|---|
| `GET /onboarding/setup?tenant_id=` | | `{details, legal, handoff, documents, missing, warnings}` |
| `PUT /onboarding/setup` | `{details?, legal?, handoff?}` | the same. Fields left out stay; empty clears |
| `POST /onboarding/documents` | multipart `file` (PDF, JPG or PNG, up to 10 MB) | `{kind, read, filled, setup}`. Fills blanks only. The file and its text are not kept; Aadhaar numbers are removed; a PAN is kept masked |

`handoff` is `{forward_emergencies, people: [{name, phone, handles, hours}], emergency_examples: []}`.
`POST /agents/setup` uses these details and this choice. It sets the agent's
`handover_mode` to `emergency_only`: `transfer_to_human` then connects only when
called with `emergency: true`; any other request becomes a message for a
callback. `handover_mode: "any"` (the default) keeps the old behaviour.

## Receptionist (owner-approved answers only)

No language model writes what this desk says. It reads an approved answer word
for word, or says it has none and queues the question for the owner.

| Route | Who | What |
|---|---|---|
| `GET /receptionist` | app | `state` (`new`, `approved`, `test_call`, `live`), `version`, `facts`, `questions`, `number` |
| `POST /receptionist/preview` | app | `{website?, description?, business_name?, language}`; suggested answers, nothing saved |
| `POST /receptionist/approve` | app | `{business_name, language, facts, version, confirmed: true}` |
| `POST /receptionist/try` | app | `{text}`; the reply a caller would hear |
| `POST /receptionist/questions/{id}` | app | `{answer, version}` |
| `POST /receptionist/activate` | app | answers the business's own number, once `/onboarding/phone` says `ready` |
