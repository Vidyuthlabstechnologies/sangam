"""Quick receptionists speak reviewed answers verbatim. Shared by phone and preview."""

from __future__ import annotations

import re
import unicodedata

from agent_brain.languages import line


_UNCONFIRMED = {
    "en": "I don’t have a confirmed answer to that yet.",
    "hi": "मेरे पास अभी इसकी पक्की जानकारी नहीं है।",
    "kn": "ಇದರ ಬಗ್ಗೆ ಸದ್ಯ ನನ್ನ ಬಳಿ ಖಚಿತ ಮಾಹಿತಿ ಇಲ್ಲ.",
    "te": "దీని గురించి నా దగ్గర ఇంకా ఖచ్చితమైన సమాచారం లేదు.",
    "ml": "ഇതിനെക്കുറിച്ച് എനിക്ക് ഇപ്പോൾ ഉറപ്പായ വിവരം ഇല്ല.",
    "ta": "இது பற்றி என்னிடம் இப்போது உறுதியான தகவல் இல்லை.",
    "mr": "याबद्दल माझ्याकडे सध्या खात्रीशीर माहिती नाही.",
    "pa": "ਇਸ ਬਾਰੇ ਮੇਰੇ ਕੋਲ ਹਾਲੇ ਪੱਕੀ ਜਾਣਕਾਰੀ ਨਹੀਂ ਹੈ।",
    "gu": "આ વિશે મારી પાસે હમણાં ખાતરીપૂર્વકની માહિતી નથી.",
    "bn": "এ বিষয়ে আমার কাছে এখনও নিশ্চিত তথ্য নেই।",
    "od": "ଏ ବିଷୟରେ ମୋ ପାଖରେ ଏବେ ନିଶ୍ଚିତ ସୂଚନା ନାହିଁ।",
}


def key(text: str) -> str:
    text = unicodedata.normalize("NFC", text).casefold()
    return " ".join("".join(" " if ch in ".,?!।॥:;-" else ch for ch in text).split())


# Deliberately conservative. Never substitute a different service's fee or
# interpret an availability question as a confirmed reservation.
_INTENTS = {
    "hours": (
        "opening hours",
        "hours",
        "timings",
        "what are your hours",
        "what are your opening hours",
        "what are your timings",
        "when are you open",
        "what time do you open",
        "दुकान कब खुलती है",
        "समय",
        "ಸಮಯ",
        "ఎప్పుడు తెరుస్తారు",
    ),
    "address": (
        "address",
        "location",
        "where are you",
        "where are you located",
        "what is your address",
        "आपका पता क्या है",
        "ನಿಮ್ಮ ವಿಳಾಸ ಏನು",
        "మీ చిరునామా ఏమిటి",
        "पता",
        "आप कहाँ हैं",
        "ವಿಳಾಸ",
        "ಎಲ್ಲಿದ್ದೀರಿ",
        "చిరునామా",
    ),
    "services": (
        "services",
        "products",
        "what do you offer",
        "what services do you offer",
        "which services do you offer",
        "ನೀವು ಯಾವ ಸೇವೆಗಳನ್ನು ನೀಡುತ್ತೀರಿ",
        "आप क्या बेचते हैं",
        "what do you sell",
        "what do you do",
        "क्या सेवाएं हैं",
        "ಸೇವೆಗಳು",
        "సేవలు",
    ),
    "contact": (
        "phone number",
        "how can i reach you",
        "contact number",
        "contact",
        "फोन नंबर",
        "ದೂರವಾಣಿ ಸಂಖ್ಯೆ",
        "ఫోన్ నంబర్",
    ),
}
_ALIASES = {key(q): name for name, options in _INTENTS.items() for q in options}


def intent(text: str) -> str:
    phrase = key(text)
    phrase = re.sub(
        r"^(?:please |can you tell me |what(?:'s| is) (?:the |your )?|how much is (?:the |a )?)",
        "",
        phrase,
    )
    return _ALIASES.get(phrase, phrase)


# Owner-inbox answers keep the caller's wording as the label. A later paraphrase
# should reuse that approved answer without guessing a different fee.
_ASKED = re.compile(
    r"\?|^(?:is|are|do|does|can|could|will|what|when|where|how|please)\b",
    re.IGNORECASE,
)
_TOPIC_STOP = {
    "a",
    "an",
    "the",
    "is",
    "are",
    "do",
    "does",
    "did",
    "you",
    "your",
    "we",
    "our",
    "also",
    "too",
    "please",
    "can",
    "could",
    "will",
    "would",
    "what",
    "when",
    "where",
    "how",
    "much",
    "many",
    "offer",
    "offers",
    "have",
    "has",
    "any",
    "for",
    "of",
    "to",
    "and",
    "or",
    "in",
    "on",
    "at",
    "fee",
    "fees",
    "price",
    "prices",
    "charge",
    "charges",
    "cost",
    "rs",
    "inr",
    "rupee",
    "rupees",
}


def topics(text: str) -> set[str]:
    found: set[str] = set()
    for token in key(text).split():
        if token.isdigit() or token in _TOPIC_STOP:
            continue
        if token.endswith("s") and len(token) > 3:
            token = token[:-1]
        found.add(token)
    return found


def _amounts(text: str) -> set[str]:
    return set(re.findall(r"\d+", key(text)))


def answer(
    question: str, facts: list[dict[str, str]], language: str
) -> tuple[str, bool]:
    """Second result tells the app to ask the owner, never the caller, for a fact."""
    wanted = intent(question)
    matches = {
        f["value"].strip()
        for f in facts
        if intent(f["label"]) == wanted and f["value"].strip()
    }
    if len(matches) == 1:
        return matches.pop(), False
    asked = topics(question)
    asked_amounts = _amounts(question)
    if asked:
        related = set()
        for fact in facts:
            label = fact["label"].strip()
            value = fact["value"].strip()
            if not value or not _ASKED.search(label):
                continue
            if not (topics(label) & asked):
                continue
            value_amounts = _amounts(value)
            if asked_amounts and value_amounts and asked_amounts != value_amounts:
                continue
            related.add(value)
        if len(related) == 1:
            return related.pop(), False
    if wanted in {"hi", "hello", "namaste", "ನಮಸ್ಕಾರ", "नमस्ते", "నమస్కారం"}:
        return {
            "en": "Hello. How can I help?",
            "hi": "नमस्ते, मैं आपकी क्या मदद करूँ?",
            "kn": "ನಮಸ್ಕಾರ, ನಿಮಗೆ ಹೇಗೆ ಸಹಾಯ ಮಾಡಲಿ?",
            "te": "నమస్కారం, మీకు ఎలా సహాయం చేయగలను?",
        }.get(language, "Namaste. How can I help?"), False
    return line(_UNCONFIRMED, language), True
