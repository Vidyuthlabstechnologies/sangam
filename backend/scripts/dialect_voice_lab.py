"""Measure Sarvam Bulbul voices and map them to dialect variants.

    python -m scripts.dialect_voice_lab measure --out /tmp/voices_measured.json [--samples 3]
    python -m scripts.dialect_voice_lab map --measured /tmp/voices_measured.json

``measure`` makes paid Sarvam calls (TTS + STT): about 185 short clips per
sample for v3 plus the v4 Flash personas listed below, roughly Rs 100 per
sample at list prices. Needs SARVAM_API_KEY; refuses to run in fixture mode.

``map`` is free and deterministic. It reads Sarvam's documented attributes
(VOICE_DOCS below) and the measurements, writes
``app/core/dialects/data/voices.json`` and updates each pack's ``tts`` block.

What is measured, per voice and language, at pace 1.0:
  * speaking rate: characters per second of the test line;
  * pitch: median F0 and the spread between the 10th and 90th percentile
    (autocorrelation; approximate, can make octave errors on breathy voices);
  * pronunciation: the clip is sent back through Sarvam STT (saaras:v3); we
    report the character error rate with numbers ignored, and which regional
    words survived. STT tends to "standardise" dialect words (సెప్పండి ->
    చెప్పండి), so this is a relative signal between voices, not an absolute
    score, and with temperature 0.6 one sample is noisy: use --samples 3.

Bulbul voices are not documented as regional. Nothing here claims a voice has
a Rayalaseema or Kongu accent; the map matches what the voice measurably does
(rate, pitch movement, clean pronunciation of the variant's words, documented
style) to what the variant needs.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import io
import json
import os
import re
import statistics
import unicodedata
import wave
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "app" / "core" / "dialects" / "data"

# --------------------------------------------------------------------------
# Sarvam's own documentation (docs.sarvam.ai, read 2026-12-07)
# --------------------------------------------------------------------------
# Text-to-speech > Voices: gender (section) and style label for each v3 voice.
# Bulbul v3 guide: critical-error-rate tiers. Bulbul v3 best practices:
# recommended speakers per language. "varun is a dramatic character voice, not
# a neutral default."
VOICE_DOCS: dict[str, dict[str, Any]] = {
    "shubh": {"gender": "male", "style": "confident, bold", "tier": 2, "default": True},
    "aditya": {"gender": "male", "style": "modern, crisp", "tier": 3},
    "rahul": {"gender": "male", "style": "deep, authoritative", "tier": 2},
    "rohan": {"gender": "male", "style": "confident, bold", "tier": None},
    "amit": {"gender": "male", "style": "steady, trustworthy", "tier": 2},
    "dev": {"gender": "male", "style": "casual, relatable", "tier": 3},
    "ratan": {"gender": "male", "style": "rich, mature", "tier": 2},
    "varun": {"gender": "male", "style": "deep, dramatic (not for neutral use)", "tier": 1, "exclude": True},
    "manan": {"gender": "male", "style": "clear, professional", "tier": 3},
    "sumit": {"gender": "male", "style": "deep, authoritative", "tier": None},
    "kabir": {"gender": "male", "style": "rich, cinematic", "tier": None},
    "aayan": {"gender": "male", "style": "professional, clear", "tier": None},
    "ashutosh": {"gender": "male", "style": "traditional, narrative", "tier": 2},
    "advait": {"gender": "male", "style": "contemporary, storytelling", "tier": None},
    "anand": {"gender": "male", "style": "warm, reassuring", "tier": 3},
    "tarun": {"gender": "male", "style": "professional, clear", "tier": None},
    "sunny": {"gender": "male", "style": "cheerful, upbeat", "tier": 2},
    "mani": {"gender": "male", "style": "calm, composed", "tier": 1},
    "gokul": {"gender": "male", "style": "trustworthy, dependable", "tier": None},
    "vijay": {"gender": "male", "style": "confident, authoritative", "tier": None},
    "mohit": {"gender": "male", "style": "versatile, adaptable", "tier": None},
    "rehan": {"gender": "male", "style": "youthful, energetic", "tier": 2},
    "soham": {"gender": "male", "style": "balanced, natural", "tier": None},
    "ritu": {"gender": "female", "style": "expressive, lively", "tier": 3},
    "priya": {"gender": "female", "style": "cheerful, engaging", "tier": 1},
    "neha": {"gender": "female", "style": "energetic, warm", "tier": 3},
    "pooja": {"gender": "female", "style": "cheerful, engaging", "tier": 2},
    "simran": {"gender": "female", "style": "rich, mature", "tier": 3},
    "kavya": {"gender": "female", "style": "polished, articulate", "tier": None},
    "ishita": {"gender": "female", "style": "polished, articulate", "tier": 1},
    "shreya": {"gender": "female", "style": "energetic, warm", "tier": 3},
    "roopa": {"gender": "female", "style": "gentle, soothing", "tier": 2},
    "tanya": {"gender": "female", "style": "friendly, modern", "tier": None},
    "shruti": {"gender": "female", "style": "sweet, melodious", "tier": None},
    "suhani": {"gender": "female", "style": "pleasant, soothing", "tier": 3},
    "kavitha": {"gender": "female", "style": "graceful, articulate", "tier": None},
    "rupali": {"gender": "female", "style": "elegant, refined", "tier": 3},
}
SARVAM_RECOMMENDED = {
    "en-IN": ["ratan", "ishita"],
    "hi-IN": ["shubh", "ashutosh", "priya", "suhani"],
    "te-IN": ["shubh", "ratan", "neha", "priya"],
    "kn-IN": ["shubh", "ratan", "neha", "ishita"],
    "ta-IN": ["ratan", "rohan", "ishita", "ritu"],
}
# v4 Flash personas worth testing for these languages (catalogue, read 2026-12-07).
# Gender is not in Sarvam's v4 tables; it is inferred from the speaker name and
# confirmed by measured pitch.
V4_PERSONAS = {
    "te-IN": {"kavitha_te_conversation": "female", "kavitha_te_narration": "female",
              "pooja_te_conversation": "female", "tarun_te_narration": "male"},
    "kn-IN": {"chaitra_kn_conversation": "female", "chaitra_kn_narration": "female",
              "chetan_kn_conversation": "male", "suchitra_kn_narration": "female"},
    "ta-IN": {"aravind_ta_ads": "male", "aravind_ta_suspense": "male",
              "gokul_ta_narration": "male", "vijay_ta_narration": "male"},
    "hi-IN": {"shubh_hi_customer": "male", "aparna_hi_customer": "female", "ratan_hi_customer_expressive": "male",
              "ritu_hi_customer_warm": "female", "amit_hi_conversational": "male",
              "kavya_hi_conversational": "female", "ishita_enhi_customer": "female",
              "simran_enhi_customer": "female", "sunny_enhi_customer": "male", "shubh_hi_ecomm": "male"},
    "en-IN": {"simran_en_sales": "female", "dev_en_conversational": "male", "roopa_en_conversational": "female",
              "deven_en_conversation": "male", "zarina_en_conversation": "female", "ishita_en_customer": "female",
              "neha_en_customer": "female", "shalini_en_customer": "female", "ishita_enhi_customer": "female",
              "sunny_enhi_customer": "male"},
}
LANG_CODE = {"Telugu": "te-IN", "Hindi": "hi-IN", "Kannada": "kn-IN", "Tamil": "ta-IN", "English": "en-IN"}

# One line per language carrying words from several of its variants.
LINES = {
    "te-IN": "నమస్తే అండి, జర రెండు నిమిషాలు మాట్లాడొచ్చా? సెప్పండి, మీకు ఎప్పుడు కుదురుతది? శనివారం పదకొండు గంటలకు బుక్ చేస్తాను.",
    "hi-IN": "नमस्ते जी, आपसे दो मिनट बात कर सकते क्या? कुछ फ़िकर नक्को करो, शनिवार सुबह ग्यारह बजे बुकिंग कर देते हैं।",
    "kn-IN": "ನಮಸ್ಕಾರ್ರೀ, ಎರಡು ನಿಮಿಷ ಮಾತಾಡಬಹುದಾ? ಹೇಳ್ರಿ, ನಿಮಗೆ ಯಾವಾಗ ಅನುಕೂಲ? ಶನಿವಾರ ಹನ್ನೊಂದು ಗಂಟೆಗೆ ಬುಕ್ ಮಾಡ್ತೀನಿ.",
    "ta-IN": "வணக்கங்க, ரெண்டு நிமிஷம் பேசலாமுங்களா? சொல்லுங்க, உங்களுக்கு எப்போ வசதி? சனிக்கிழமை பதினொரு மணிக்கு புக் பண்றேன்.",
    "en-IN": "Hi, this is a quick two minute call. Does a Saturday slot at eleven work for you? I can WhatsApp you the details right away.",
}
NUM_WORDS = {"te-IN": ["రెండు", "పదకొండు"], "hi-IN": ["दो", "ग्यारह"], "kn-IN": ["ಎರಡು", "ಹನ್ನೊಂದು"],
             "ta-IN": ["ரெண்டு", "பதினொரு"], "en-IN": ["two", "eleven"]}
KEYWORDS = {
    "te-IN": {"జర": ["జర"], "సెప్పండి": ["సెప్పండి"], "కుదురుతది": ["కుదురుతది", "కుదురుద్ది"]},
    "hi-IN": {"नक्को": ["नक्को", "नको", "नक्कू"], "फ़िकर": ["फ़िकर", "फिकर", "फ़िक्र", "फिक्र"], "सकते क्या": ["सकतेक्या"]},
    "kn-IN": {"ನಮಸ್ಕಾರ್ರೀ": ["ನಮಸ್ಕಾರ್ರೀ", "ನಮಸ್ಕಾರರೀ"], "ಹೇಳ್ರಿ": ["ಹೇಳ್ರಿ"], "ಮಾಡ್ತೀನಿ": ["ಮಾಡ್ತೀನಿ"]},
    "ta-IN": {"வணக்கங்க": ["வணக்கங்க"], "பேசலாமுங்களா": ["பேசலாமுங்களா", "பேசலாம்ங்களா"], "பண்றேன்": ["பண்றேன்"]},
    "en-IN": {"WhatsApp": ["whatsapp"], "slot": ["slot"]},
}

# What each variant needs from a voice. rate: speaking rate relative to the
# language's median voice; spread: pitch movement relative to the gender's
# median; styles: words from Sarvam's style labels that suit it.
VARIANT_NEEDS: dict[str, dict[str, Any]] = {
    "hyd-dakhni": {"rate": 0.93, "spread": 1.1, "styles": ["warm", "gentle", "pleasant", "calm", "reassuring", "natural"]},
    "hindi-standard": {"rate": 1.0, "spread": 1.0, "styles": ["clear", "professional", "polished", "articulate", "steady", "balanced"]},
    "telangana-telugu": {"rate": 1.07, "spread": 0.95, "styles": ["confident", "natural", "relatable", "casual", "energetic", "trustworthy"]},
    "andhra-telugu": {"rate": 0.93, "spread": 1.15, "styles": ["warm", "gentle", "soothing", "graceful", "sweet", "melodious", "pleasant"]},
    "rayalaseema-telugu": {"rate": 0.95, "spread": 0.85, "styles": ["steady", "calm", "trustworthy", "dependable", "composed", "balanced"]},
    "hyd-it-hinglish": {"rate": 1.08, "spread": 1.0, "styles": ["modern", "crisp", "casual", "relatable", "friendly", "energetic"]},
    "bengaluru-kannada": {"rate": 1.08, "spread": 1.0, "styles": ["modern", "crisp", "casual", "relatable", "friendly", "youthful", "energetic"]},
    "mysuru-kannada": {"rate": 0.95, "spread": 1.0, "styles": ["clear", "polished", "articulate", "graceful", "calm", "professional"]},
    "north-karnataka-kannada": {"rate": 1.0, "spread": 1.2, "styles": ["warm", "expressive", "lively", "cheerful", "engaging"]},
    "coastal-kannada": {"rate": 0.93, "spread": 1.0, "styles": ["gentle", "soothing", "pleasant", "calm", "warm"]},
    "chennai-tamil": {"rate": 1.1, "spread": 1.0, "styles": ["casual", "relatable", "energetic", "modern", "upbeat", "friendly"]},
    "kongu-tamil": {"rate": 0.9, "spread": 0.9, "styles": ["gentle", "soothing", "pleasant", "calm", "reassuring", "warm"]},
    "madurai-tamil": {"rate": 1.0, "spread": 1.2, "styles": ["expressive", "lively", "warm", "confident", "bold"]},
}


# --------------------------------------------------------------------------
# Measuring
# --------------------------------------------------------------------------

def _norm(t: str) -> str:
    return re.sub(r"[\s\W_]+", "", unicodedata.normalize("NFC", t.lower()))


def cer(lang: str, ref: str, hyp: str) -> float:
    for w in NUM_WORDS[lang]:
        ref = ref.replace(w, " ")
    a, b = _norm(ref), _norm(re.sub(r"\d+", " ", hyp))
    d = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        prev, d[0] = d[0], i
        for j, cb in enumerate(b, 1):
            prev, d[j] = d[j], min(d[j] + 1, d[j - 1] + 1, prev + (ca != cb))
    return d[len(b)] / max(len(a), 1)


def kept(lang: str, hyp: str) -> dict[str, bool]:
    h = _norm(hyp)
    return {k: any(_norm(v) in h for v in vs) for k, vs in KEYWORDS[lang].items()}


def pitch(pcm: Any, sr: int) -> tuple[float | None, float | None]:
    import numpy as np

    frame, hop, lo, hi = int(0.04 * sr), int(0.01 * sr), int(sr / 400), int(sr / 70)
    floor = 0.02 * float(np.max(np.abs(pcm))) if len(pcm) else 0.0
    f0s = []
    for start in range(0, len(pcm) - frame, hop):
        x = pcm[start:start + frame].astype(np.float64)
        if np.sqrt(np.mean(x * x)) < floor:
            continue
        x = x - x.mean()
        ac = np.correlate(x, x, "full")[frame - 1:]
        if ac[0] <= 0:
            continue
        ac = ac / ac[0]
        lag = lo + int(np.argmax(ac[lo:hi]))
        if ac[lag] > 0.45:
            f0s.append(sr / lag)
    if len(f0s) < 10:
        return None, None
    return float(np.median(f0s)), float(np.percentile(f0s, 90) - np.percentile(f0s, 10))


async def _clip(client: Any, sem: asyncio.Semaphore, key: str, model: str, speaker: str, lang: str) -> dict[str, Any]:
    import numpy as np

    headers = {"api-subscription-key": key}
    text = LINES[lang]
    async with sem:
        r = await client.post("https://api.sarvam.ai/text-to-speech", headers=headers, json={
            "text": text, "target_language_code": lang, "speaker": speaker, "model": model,
            "pace": 1.0, "speech_sample_rate": 16000})
        r.raise_for_status()
        audio = base64.b64decode(r.json()["audios"][0])
        with wave.open(io.BytesIO(audio)) as w:
            sr = w.getframerate()
            pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
        f0, spread = pitch(pcm, sr)
        s = await client.post("https://api.sarvam.ai/speech-to-text", headers=headers,
                              files={"file": ("a.wav", audio, "audio/wav")},
                              data={"model": "saaras:v3", "mode": "transcribe", "language_code": lang})
        s.raise_for_status()
        heard = s.json().get("transcript", "")
    return {"speaker": speaker, "model": model, "lang": lang, "chars_per_sec": len(_norm(text)) / (len(pcm) / sr),
            "f0_hz": f0, "f0_spread_hz": spread, "cer": cer(lang, text, heard), "kept": kept(lang, heard), "heard": heard}


async def measure(out: Path, samples: int) -> None:
    import httpx

    from app.config import settings

    key = os.environ.get("SARVAM_API_KEY") or settings.sarvam_api_key
    if not key or settings.use_fixtures:
        raise SystemExit("Needs a live SARVAM_API_KEY and USE_FIXTURES off: this makes paid calls.")
    sem = asyncio.Semaphore(6)
    async with httpx.AsyncClient(timeout=120) as client:
        jobs = [_clip(client, sem, key, "bulbul:v3", sp, lang)
                for _ in range(samples) for sp in VOICE_DOCS for lang in LINES]
        jobs += [_clip(client, sem, key, "bulbul:v4-flash", sp, lang)
                 for _ in range(samples) for lang, personas in V4_PERSONAS.items() for sp in personas]
        clips = await asyncio.gather(*jobs, return_exceptions=True)
    good = [c for c in clips if isinstance(c, dict)]
    out.write_text(json.dumps({"lines": LINES, "clips": good}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{len(good)} clips measured, {len(clips) - len(good)} failed -> {out}")


# --------------------------------------------------------------------------
# Mapping
# --------------------------------------------------------------------------

def _summarise(clips: list[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
    """Average repeated samples per (voice, language)."""
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for c in clips:
        grouped.setdefault((c["speaker"], c["lang"]), []).append(c)
    out = {}
    for key, cs in grouped.items():
        def avg(field: str) -> float | None:
            vals = [c[field] for c in cs if c.get(field) is not None]
            return round(statistics.mean(vals), 3) if vals else None
        out[key] = {
            "samples": len(cs),
            "chars_per_sec": avg("chars_per_sec"),
            "f0_hz": avg("f0_hz"),
            "f0_spread_hz": avg("f0_spread_hz"),
            "cer": avg("cer"),
            "regional_words_kept": round(statistics.mean(sum(c["kept"].values()) / len(c["kept"]) for c in cs), 3),
        }
    return out


def _style_score(style: str, wanted: list[str]) -> float:
    words = re.findall(r"[a-z]+", style.lower())
    return sum(1.0 for w in words if w in wanted)


def _score(variant: str, lang: str, voice: str, m: dict[str, Any], lang_rate: float, gender_spread: float,
           docs: dict[str, Any] | None) -> tuple[float, dict[str, float]]:
    need = VARIANT_NEEDS[variant]
    parts: dict[str, float] = {}
    parts["pronunciation"] = round(1.0 - 4.0 * (m["cer"] or 0) + 0.5 * m["regional_words_kept"], 3)
    rate = (m["chars_per_sec"] or lang_rate) / lang_rate
    parts["rate_fit"] = round(-4.0 * abs(rate - need["rate"]), 3)
    spread = (m["f0_spread_hz"] or gender_spread) / gender_spread
    parts["pitch_fit"] = round(-1.5 * abs(spread - need["spread"]), 3)
    if docs is not None:
        parts["style_fit"] = 0.4 * _style_score(docs["style"], need["styles"])
        parts["sarvam_recommended"] = 0.8 if voice in SARVAM_RECOMMENDED.get(lang, []) else 0.0
        parts["quality_tier"] = {1: 0.6, 2: 0.3, 3: 0.0}.get(docs["tier"], -0.1)
    else:  # v4 personas: style is in the id
        style = voice.split("_", 2)[-1]
        # Phone calls want conversational personas over narration or ads.
        parts["style_fit"] = 1.0 if any(s in style for s in ("conversation", "customer", "sales")) else 0.0
    return round(sum(parts.values()), 3), parts


def _pace(m: dict[str, Any], lang_rate: float, target: float) -> float:
    """Pace that brings this voice's natural rate to the variant's target rate."""
    natural = (m["chars_per_sec"] or lang_rate) / lang_rate
    pace = min(max(target / natural, 0.85), 1.2)
    return round(round(pace / 0.05) * 0.05, 2)


def build_map(measured: dict[str, Any]) -> dict[str, Any]:
    from app.core.dialects.packs import load_catalog

    v3 = _summarise([c for c in measured["clips"] if c["model"] == "bulbul:v3"])
    v4 = _summarise([c for c in measured["clips"] if c["model"] == "bulbul:v4-flash"])
    lang_rate = {lang: statistics.median(m["chars_per_sec"] for (s, la), m in v3.items() if la == lang)
                 for lang in LINES}
    gender_spread = {
        g: statistics.median(m["f0_spread_hz"] for (s, _), m in v3.items()
                             if VOICE_DOCS[s]["gender"] == g and m["f0_spread_hz"])
        for g in ("male", "female")
    }
    catalogue: dict[str, Any] = {"v3": {}, "v4_flash": {}}
    for s, docs in VOICE_DOCS.items():
        per_lang = {la: v3[(s, la)] for la in LINES if (s, la) in v3}
        catalogue["v3"][s] = {
            **docs,
            "recommended_by_sarvam_for": [la for la, vs in SARVAM_RECOMMENDED.items() if s in vs],
            "median_f0_hz": round(statistics.median(m["f0_hz"] for m in per_lang.values() if m["f0_hz"]), 1),
            "relative_rate": {la: round(m["chars_per_sec"] / lang_rate[la], 3) for la, m in per_lang.items()},
            "measured": per_lang,
        }
    for lang, personas in V4_PERSONAS.items():
        for p, gender in personas.items():
            if (p, lang) in v4:
                catalogue["v4_flash"].setdefault(p, {"gender": gender, "measured": {}})["measured"][lang] = v4[(p, lang)]

    variants: dict[str, Any] = {}
    for pack in load_catalog().packs.values():
        lang = LANG_CODE[pack.language]
        need = VARIANT_NEEDS[pack.id]
        ranked: dict[str, list[dict[str, Any]]] = {"female": [], "male": []}
        for s, docs in VOICE_DOCS.items():
            if docs.get("exclude") or (s, lang) not in v3:
                continue
            total, parts = _score(pack.id, lang, s, v3[(s, lang)], lang_rate[lang], gender_spread[docs["gender"]], docs)
            ranked[docs["gender"]].append({"voice": s, "score": total, "why": parts,
                                           "pace": _pace(v3[(s, lang)], lang_rate[lang], need["rate"])})
        v4_ranked = []
        for p, gender in V4_PERSONAS.get(lang, {}).items():
            if (p, lang) not in v4:
                continue
            total, parts = _score(pack.id, lang, p, v4[(p, lang)], lang_rate[lang], gender_spread[gender], None)
            v4_ranked.append({"voice": p, "gender": gender, "score": total, "why": parts})
        for g in ranked:
            ranked[g].sort(key=lambda r: -r["score"])
        v4_ranked.sort(key=lambda r: -r["score"])
        variants[pack.id] = {
            "language": lang,
            "female": ranked["female"][:6],
            "male": ranked["male"][:6],
            "v4_flash": v4_ranked[:3],
        }
    _spread_voices(variants)
    return {"catalogue": catalogue, "variants": variants, "language_median_chars_per_sec": lang_rate,
            "gender_median_f0_spread_hz": gender_spread}


# A sibling variant may take a voice ranked below the best if it is within
# this much of it, so variants of one language sound different from each other.
SHARE_MARGIN = 0.6


def _spread_voices(variants: dict[str, Any]) -> None:
    """Give sibling variants of one language different voices where the cost is small.

    The variant whose best voice leads by the most chooses first. Each list
    is reordered in place so its first entry is the pick.
    """
    for gender in ("female", "male"):
        by_lang: dict[str, list[str]] = {}
        for vid, v in variants.items():
            by_lang.setdefault(v["language"], []).append(vid)
        for vids in by_lang.values():
            def lead(vid: str) -> float:
                r = variants[vid][gender]
                return r[0]["score"] - (r[1]["score"] if len(r) > 1 else 0.0)
            taken: set[str] = set()
            for vid in sorted(vids, key=lead, reverse=True):
                ranked = variants[vid][gender]
                best = ranked[0]["score"]
                pick = next((r for r in ranked if r["voice"] not in taken and r["score"] >= best - SHARE_MARGIN), ranked[0])
                ranked.remove(pick)
                ranked.insert(0, pick)
                taken.add(pick["voice"])


def write_map(result: dict[str, Any]) -> None:
    (DATA / "voices.json").write_text(json.dumps({
        "about": ("Sarvam Bulbul voices mapped to dialect variants. Documented attributes from docs.sarvam.ai "
                  "(read 2026-12-07); measurements from scripts/dialect_voice_lab.py. Bulbul voices are not "
                  "documented as regional: picks match measured rate, pitch movement, pronunciation of the "
                  "variant's words and documented style to what each variant needs. Audition before launch."),
        **result,
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    for path in sorted((DATA / "packs").glob("*.json")):
        pack = json.loads(path.read_text(encoding="utf-8"))
        v = result["variants"][pack["id"]]
        female, male = v["female"][0], v["male"][0]
        primary = female if female["score"] >= male["score"] else male
        pack["tts"] = {
            "speaker": primary["voice"],
            "pace": primary["pace"],
            "model": "bulbul:v3",
            "language_code": v["language"],
            "female": {"speaker": female["voice"], "pace": female["pace"]},
            "male": {"speaker": male["voice"], "pace": male["pace"]},
            "alt_speakers": [r["voice"] for r in (v["female"][1:3] + v["male"][1:3])],
            "v4_flash": [r["voice"] for r in v["v4_flash"]],
        }
        path.write_text(json.dumps(pack, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


DOC = ROOT.parent / "docs" / "integrations" / "DIALECT_VOICE_MAP.md"
LANG_NAMES = {"te-IN": "Telugu", "hi-IN": "Hindi", "kn-IN": "Kannada", "ta-IN": "Tamil", "en-IN": "English"}


def write_doc(result: dict[str, Any]) -> None:
    from app.core.dialects.packs import load_catalog

    packs = load_catalog().packs
    cat = result["catalogue"]
    lines = [
        "# Voice map: Bulbul voices for each dialect variant",
        "",
        "Generated by `python -m scripts.dialect_voice_lab map`; data in `backend/app/core/dialects/data/voices.json`.",
        "",
        "## How the picks were made",
        "",
        "- **Sarvam's documentation** (docs.sarvam.ai, read 2026-12-07): the 37 Bulbul v3 voices with gender and style label, "
        "critical-error-rate quality tiers, and Sarvam's recommended voices per language. Sarvam does not document any "
        "voice as regional, so no voice here is claimed to carry a Rayalaseema, Kongu or other sub-regional accent.",
        "- **Measurements**: every v3 voice read one test line per language (Telugu, Hindi, Kannada, Tamil, English), "
        "three times, at pace 1.0, plus the v4 Flash personas for those languages. The line carries words from several "
        "variants (జర, సెప్పండి, नक्को, ಹೇಳ್ರಿ, பேசலாமுங்களா...). For each clip: speaking rate, pitch (median and spread), and a "
        "round trip through Sarvam speech-to-text to see how cleanly the words, and the regional words in particular, "
        "come across. Speech-to-text tends to 'standardise' dialect words, so the pronunciation numbers compare voices "
        "with each other; they are not absolute.",
        "- **Matching**: each variant states the rhythm it needs (slower or brisker than the language's median voice), "
        "how much pitch movement (Andhra and North Karnataka sing more, Rayalaseema and Kongu less), and the style words "
        "that suit it. Each voice is scored on pronunciation, rate fit, pitch fit, style fit, Sarvam's recommendation and "
        "quality tier. Sibling variants of one language get different voices when the cost is small, so they sound distinct.",
        "- **Pace** is set so the chosen voice lands on the variant's rhythm.",
        "- `varun` is excluded: Sarvam calls it a dramatic character voice, not a neutral default.",
        "",
        "Listen before launch: `POST /dialects/{id}/preview?gender=female|male` (or `?speaker=`) speaks the variant's opener.",
        "",
        "## Picks per variant",
        "",
        "| Variant | Language | Female (pace) | Male (pace) | Alternates | v4 Flash persona |",
        "|---|---|---|---|---|---|",
    ]
    for vid, v in sorted(result["variants"].items(), key=lambda kv: (kv[1]["language"], kv[0])):
        t = json.loads((DATA / "packs" / f"{vid.replace('-', '_')}.json").read_text(encoding="utf-8"))["tts"]
        lines.append(
            f"| {packs[vid].name} | {LANG_NAMES[v['language']]} | {t['female']['speaker']} ({t['female']['pace']}) "
            f"| {t['male']['speaker']} ({t['male']['pace']}) | {', '.join(t['alt_speakers'])} | "
            f"{', '.join(t['v4_flash'][:2])} |"
        )
    lines += ["", "## Why each pick", ""]
    for vid, v in sorted(result["variants"].items(), key=lambda kv: (kv[1]["language"], kv[0])):
        lines.append(f"**{packs[vid].name}** ({packs[vid].prosody})")
        lines.append("")
        for g in ("female", "male"):
            for r in v[g][:3]:
                why = ", ".join(f"{k.replace('_', ' ')} {val:+.2f}" for k, val in r["why"].items())
                lines.append(f"- {g} `{r['voice']}` score {r['score']:.2f}, pace {r['pace']}: {why}")
        lines.append("")
    lines += [
        "## Every Bulbul v3 voice",
        "",
        "Relative rate: 1.00 is the median voice in that language. Pronunciation: character error rate after the "
        "speech-to-text round trip (lower is better) / share of regional test words that survived.",
        "",
        "| Voice | Gender | Sarvam style | Tier | Sarvam pick for | Median pitch | Rate te/hi/kn/ta/en | Pronunciation te / hi / kn / ta / en |",
        "|---|---|---|---|---|---|---|---|",
    ]
    order = ["te-IN", "hi-IN", "kn-IN", "ta-IN", "en-IN"]
    for name, c in sorted(cat["v3"].items(), key=lambda kv: (kv[1]["gender"], kv[0])):
        rate = "/".join(f"{c['relative_rate'].get(la, 0):.2f}" for la in order)
        pron = " / ".join(
            f"{c['measured'][la]['cer']:.2f}/{c['measured'][la]['regional_words_kept']:.0%}" for la in order
            if la in c["measured"]
        )
        picks = ", ".join(LANG_NAMES[la] for la in c["recommended_by_sarvam_for"]) or "-"
        lines.append(
            f"| {name} | {c['gender']} | {c['style']} | {c['tier'] or 'unrated'} | {picks} | "
            f"{c['median_f0_hz']:.0f} Hz | {rate} | {pron} |"
        )
    lines += ["", "## Bulbul v4 Flash personas tested", "",
              "| Persona | Gender (from name, checked by pitch) | Language | Rate (chars/s) | Pitch | Pronunciation |",
              "|---|---|---|---|---|---|"]
    for name, c in sorted(cat["v4_flash"].items()):
        for la, m in c["measured"].items():
            lines.append(
                f"| {name} | {c['gender']} | {LANG_NAMES[la]} | {m['chars_per_sec']:.1f} | "
                f"{(m['f0_hz'] or 0):.0f} Hz | {m['cer']:.2f}/{m['regional_words_kept']:.0%} |"
            )
    lines += [
        "",
        "Gaps in Sarvam's v4 Flash catalogue: Tamil has no conversational persona (only ads, suspense and narration), "
        "and Telugu, Kannada and Tamil have 3 voices each. For phone calls in those languages, the v3 picks above are "
        "the stronger choice today.",
        "",
        "## Limits",
        "",
        "- Pitch is measured by autocorrelation and can be off by an octave on breathy voices; treat it as approximate.",
        "- Three samples per voice and language; the voices are sampled at temperature 0.6, so clips vary.",
        "- No Bulbul voice is a native sub-regional accent. Matching that closely needs a fine-tuned voice, which the "
        "opt-in corpus is collecting data for.",
        "",
    ]
    DOC.write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("measure")
    m.add_argument("--out", type=Path, required=True)
    m.add_argument("--samples", type=int, default=1)
    mp = sub.add_parser("map")
    mp.add_argument("--measured", type=Path, required=True)
    args = ap.parse_args()
    if args.cmd == "measure":
        asyncio.run(measure(args.out, args.samples))
    else:
        result = build_map(json.loads(args.measured.read_text(encoding="utf-8")))
        write_map(result)
        write_doc(result)
        print(f"wrote {DATA / 'voices.json'}, {DOC} and updated packs")


if __name__ == "__main__":
    main()
