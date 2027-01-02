"""Does the caller's last word end their turn? Pure text rules, no Pipecat.

Used by fast/endpoint.py. Hindi is verb-final, so a finite verb, auxiliary,
polite imperative or closing word at the end is a clear turn end; a
postposition or conjunction ("ko", "aur") is not. A lone "haan"/"achha" is
not either: callers say it and go on. Any language: a question mark is.
"""

from __future__ import annotations

import re

# Words that end a Hindi sentence: auxiliaries, finite verbs, polite
# imperatives, closings. Devanagari as Saaras writes it.
HI_END_WORDS = {
    "है", "हैं", "था", "थी", "थे", "हूँ", "हूं", "हो", "होगा", "होगी", "होंगे",
    "चाहिए", "सकता", "सकती", "सकते", "रहेगा", "रहेगी", "रहेंगे", "मिलेगा", "मिलेगी",
    "दीजिए", "दीजिये", "बताइए", "बताइये", "बोलिए", "बोलिये", "कीजिए", "कीजिये",
    "करिए", "करिये", "चलिए", "रुकिए", "सुनिए", "देखिए", "जाइए", "आइए",
    "धन्यवाद", "शुक्रिया", "बाय", "नमस्ते", "नहीं", "गया", "गई", "गए", "लिया", "दिया",
    "किया", "हुआ", "हुई", "कहा", "क्या", "कब", "कहाँ", "कैसे", "कितना", "कितने", "कितनी",
}
# Endings of finite verb forms: future (-ega, -egi, -enge, -unga), polite imperative (-iye).
HI_END_SUFFIXES = ("ेगा", "ेगी", "ेंगे", "ूँगा", "ूँगी", "ूंगा", "ूंगी", "िए", "िये", "इए", "इये")
# A lone answer word: often followed by more, so never a clear ending alone.
HI_LONE = {"हाँ", "हां", "जी", "अच्छा", "ठीक", "ओके", "हम्म", "हाँजी"}

_PUNCT = re.compile(r"[\s।॥.,!;:\"'()\-]+$")
_WORD = re.compile(r"[^\s।॥.,!?;:\"'()\-]+")


def clear_ending(text: str, language: str) -> bool:
    """True when the transcript's last word plainly ends a turn."""
    t = text.strip()
    if not t:
        return False
    if _PUNCT.sub("", t).endswith("?"):
        return True
    words = _WORD.findall(t)
    if not words:
        return False
    if not language.startswith("hi"):
        return False
    last = words[-1]
    if len(words) == 1 and last in HI_LONE:
        return False
    if last in HI_END_WORDS or last.endswith(HI_END_SUFFIXES):
        return True
    # "ठीक है" / "हाँ जी" style two-word closers.
    return len(words) >= 2 and words[-2] in {"ठीक", "हाँ", "जी"} and last in {"है", "जी", "हैं"}
