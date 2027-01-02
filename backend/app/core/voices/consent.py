"""The spoken consent check that every cloned voice must pass.

The person whose voice is cloned reads a short script at the start of the
voice sample. It names them, names the business and contains two code words
picked at random for this one request. The server transcribes the start of the
recording and accepts it only if the code words were spoken and the rest
broadly matches. The sample and the consent are one continuous recording, and
the provider rejects clips with more than one speaker, so the voice that gave
consent is the voice that gets cloned.

This does not prove identity (nobody checks an ID card); it proves the speaker
said, today, that this business may use their voice. The account owner also
attests it in the app, and the record is kept.
"""
from __future__ import annotations

import difflib
import secrets
import unicodedata
from dataclasses import dataclass

# Code words: short, common nouns that speech recognition writes the same way
# every time. Two of them give a few hundred combinations; with a 15-minute
# expiry and one use per script, an old recording cannot carry them.
CODE_WORDS = {
    "te": [
        "మామిడి", "అరటి", "నది", "కొండ", "చంద్రుడు", "సూర్యుడు", "పులి", "ఏనుగు",
        "చిలుక", "కమలం", "గంట", "పడవ", "బంగారం", "నెమలి", "చెట్టు", "పువ్వు",
    ],
    "hi": [
        "आम", "केला", "नदी", "पहाड़", "चाँद", "सूरज", "शेर", "हाथी",
        "तोता", "कमल", "घंटी", "नाव", "सोना", "मोर", "पेड़", "फूल",
    ],
    "en": [
        "mango", "river", "tiger", "lotus", "silver", "peacock", "banana", "mountain",
        "parrot", "candle", "ocean", "jasmine", "thunder", "pebble", "saffron", "lantern",
    ],
}

SCRIPTS = {
    "te": (
        "నా పేరు {speaker}. {business} వారి AI ఫోన్ కాల్స్‌లో నా గొంతు వాడటానికి "
        "నేను అనుమతి ఇస్తున్నాను. కోడ్ పదాలు: {w1}, {w2}."
    ),
    "hi": (
        "मेरा नाम {speaker} है। मेरी अनुमति है कि {business} अपनी AI फ़ोन कॉल्स में "
        "मेरी आवाज़ इस्तेमाल करे। कोड शब्द: {w1}, {w2}।"
    ),
    "en": (
        "My name is {speaker}. I allow {business} to use my voice in its AI phone calls. "
        "My code words are {w1} and {w2}."
    ),
}

# What the speaker says after the script, so the sample has enough natural
# speech (the provider uses up to the first 60 seconds). Everyday phone talk
# clones better for calls than read-aloud news.
CONTINUE_TEXT = {
    "te": (
        "నమస్తే అండీ, ఎలా ఉన్నారు? మా షాప్ ఉదయం తొమ్మిది నుంచి రాత్రి తొమ్మిది వరకు "
        "తెరిచి ఉంటుంది. మీకు ఏం కావాలో చెప్పండి, నేను నోట్ చేసుకుంటాను. "
        "సరే అండీ, అలాగే. ఇంకేమైనా సహాయం కావాలంటే చెప్పండి. థాంక్యూ, మంచి రోజు!"
    ),
    "hi": (
        "नमस्ते जी, कैसे हैं आप? हमारी दुकान सुबह नौ बजे से रात नौ बजे तक खुली रहती है। "
        "आपको क्या चाहिए, बताइए, मैं नोट कर लेती हूँ। अच्छा, ठीक है जी। "
        "और कुछ मदद चाहिए तो बताइए। धन्यवाद, आपका दिन अच्छा हो!"
    ),
    "en": (
        "Hello, how are you doing today? Our shop is open from nine in the morning to "
        "nine at night. Tell me what you need and I will note it down. Okay, sure, "
        "no problem at all. If there is anything else, just let me know. Thank you, have a good day!"
    ),
}

CODE_WORD_MIN_SIMILARITY = 0.75
SCRIPT_MIN_SIMILARITY = 0.55


def script_language(language: str) -> str:
    """Telugu and Hindi have their own script; other languages read the English one."""
    return language if language in SCRIPTS else "en"


@dataclass(frozen=True)
class ConsentScript:
    language: str
    text: str
    code_words: tuple[str, str]
    continue_text: str


def make_script(language: str, speaker_name: str, business_name: str) -> ConsentScript:
    lang = script_language(language)
    words = CODE_WORDS[lang]
    w1 = secrets.choice(words)
    w2 = secrets.choice([w for w in words if w != w1])
    text = SCRIPTS[lang].format(speaker=speaker_name.strip(), business=business_name.strip(), w1=w1, w2=w2)
    return ConsentScript(lang, text, (w1, w2), CONTINUE_TEXT[lang])




def normalise(text: str) -> str:
    """Fold spellings speech recognition varies on, so matching is about words."""
    t = unicodedata.normalize("NFC", text or "").lower()
    t = t.replace("\u093c", "")  # Devanagari nukta: ज़ / ज
    t = t.replace("\u0901", "\u0902")  # chandrabindu -> anusvara
    t = t.replace("\u200c", "").replace("\u200d", "")  # zero-width (non-)joiners
    # Drop punctuation and symbols by Unicode category. A regex like [^\w\s]
    # would also strip Indic vowel signs, which are combining marks, not \w.
    t = "".join(" " if unicodedata.category(ch)[0] in "PS" else ch for ch in t)
    return " ".join(t.split())


def _best_token_match(word: str, tokens: list[str]) -> float:
    target = normalise(word)
    candidates = tokens + [a + b for a, b in zip(tokens, tokens[1:])]
    best = 0.0
    for c in candidates:
        best = max(best, difflib.SequenceMatcher(None, target, c).ratio())
    return best


@dataclass(frozen=True)
class ConsentCheck:
    passed: bool
    score: float
    reason: str


def check_transcript(transcript: str, script: str, code_words: tuple[str, ...]) -> ConsentCheck:
    """Did the recording start with the consent script, code words included?"""
    said = normalise(transcript)
    if not said:
        return ConsentCheck(False, 0.0, "No speech was heard at the start of the recording.")
    tokens = said.split()
    word_scores = [_best_token_match(w, tokens) for w in code_words]
    expected = normalise(script)
    # Compare against the start of what was said: the sample continues after
    # the script, and that part should not count against it.
    head = said[: int(len(expected) * 1.3) + 10]
    script_score = difflib.SequenceMatcher(None, expected, head).ratio()
    score = round(min(min(word_scores), 1.0) * 0.5 + script_score * 0.5, 3)
    if min(word_scores) < CODE_WORD_MIN_SIMILARITY:
        return ConsentCheck(False, score, "The code words were not heard. Read the consent text exactly as shown.")
    if script_score < SCRIPT_MIN_SIMILARITY:
        return ConsentCheck(False, score, "The consent text did not match. Read it exactly as shown, at the start.")
    return ConsentCheck(True, score, "")
