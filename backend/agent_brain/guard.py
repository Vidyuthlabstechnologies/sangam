"""Checks every reply before it is spoken.

Three things went wrong in our December test calls: answers ran too long, the
model rounded or invented a price, and it ignored "let me talk to a person".
This module is the code-side safety net for all three. The prompt asks for the
same behaviour, but a prompt is a request and this is a check.

Pure Python, no app imports: the call engine runs it in the call pipeline and
the backend runs it in the text test.
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field

from agent_brain.languages import CONFIRM_LATER, line

# Indian scripts' digits -> ASCII, so "₹४५०" and "₹450" compare equal.
_DIGIT_BLOCKS = (0x0966, 0x09E6, 0x0A66, 0x0AE6, 0x0B66, 0x0BE6, 0x0C66, 0x0CE6, 0x0D66)
_DIGITS = {chr(base + i): str(i) for base in _DIGIT_BLOCKS for i in range(10)}
_DIGIT_TABLE = str.maketrans(_DIGITS)

_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
# Words that make even a small number a money or quantity claim.
_MONEY = re.compile(
    r"(₹|\brs\.?|\binr\b|rupee|रुपय|रुपए|रु\.|%|percent|प्रतिशत|రూపాయ|ரூபாய|ರೂಪಾಯ|രൂപ|रुपये|টাকা|ਰੁਪਏ|ଟଙ୍କା)",
    re.IGNORECASE,
)
_SENTENCE_END = re.compile(r"(?<=[.?!।॥])\s+")
_MARKUP = re.compile(r"[*_#`>|~]+|^\s*[-•]\s*", re.MULTILINE)
_EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]")

# Small counts ("two minutes", "2 BHK") are fine without a source, unless a
# money word is next to them.
FREE_UP_TO = 10
# India's emergency numbers. A caller in danger must hear them.
EMERGENCY_NUMBERS = frozenset({"112", "108"})


def to_ascii_digits(text: str) -> str:
    return text.translate(_DIGIT_TABLE)


def _canonical(raw: str) -> str:
    value = raw.replace(",", "")
    if "." in value:
        value = value.rstrip("0").rstrip(".")
    return value.lstrip("0") or "0"


def numbers_in(text: str) -> set[str]:
    return {_canonical(m.group()) for m in _NUMBER.finditer(to_ascii_digits(text or ""))}


@dataclass
class GuardResult:
    text: str
    changed: bool = False
    # Numbers the reply stated that no fact, caller turn or tool result gave.
    unverified: list[str] = field(default_factory=list)
    shortened: bool = False


def clean(text: str) -> str:
    """Strip what a phone voice cannot say: markdown, bullets, emojis, extra spaces."""
    text = _EMOJI.sub("", text or "")
    text = _MARKUP.sub("", text)
    return re.sub(r"\s+", " ", text).strip()


def sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENTENCE_END.split(text) if s.strip()]


def _merge_tiny(parts: list[str]) -> list[str]:
    """Join "Sure!" or "जी।" onto the next sentence, so it does not use up a turn."""
    out: list[str] = []
    carry = ""
    for part in parts:
        if len(part.split()) <= 2 and part is not parts[-1]:
            carry = f"{carry} {part}".strip()
            continue
        out.append(f"{carry} {part}".strip())
        carry = ""
    if carry:
        out.append(carry)
    return out


def shorten(text: str, max_sentences: int = 2, max_words: int = 35) -> tuple[str, bool]:
    """Keep a reply to a phone-sized turn, ending on whole sentences.

    If the reply's closing question would be cut, it is kept as long as the
    turn stays near the word budget, because the question keeps the call moving.
    """
    parts = _merge_tiny(sentences(text))
    if not parts:
        return text, False
    kept: list[str] = []
    words = 0
    for part in parts:
        n = len(part.split())
        if kept and (len(kept) >= max_sentences or words + n > max_words):
            break
        kept.append(part)
        words += n
    if len(kept) == len(parts):
        return " ".join(kept), False
    dropped = parts[len(kept):]
    questions = [p for p in dropped if p.endswith("?")]
    if questions and not kept[-1].endswith("?"):
        question = questions[-1]
        if words + len(question.split()) <= max_words + 10:
            kept.append(question)
        elif len(kept) > 1:
            kept[-1] = question
    return " ".join(kept), True


def _sentence_unverified(sentence: str, allowed: set[str], free_up_to: int = FREE_UP_TO) -> list[str]:
    plain = to_ascii_digits(sentence)
    bad = []
    for m in _NUMBER.finditer(plain):
        value = _canonical(m.group())
        if value in allowed:
            continue
        try:
            small = float(value) <= free_up_to
        except ValueError:
            small = False
        # A money word right next to the number ("Rs 5", "5 रुपये", "5%").
        money = bool(_MONEY.search(plain[max(0, m.start() - 6): m.end() + 10]))
        if (small or value in EMERGENCY_NUMBERS) and not money:
            continue
        bad.append(value)
    return bad


def unverified_numbers(text: str, sources: Iterable[str], free_up_to: int = FREE_UP_TO) -> list[str]:
    """Numbers in `text` that appear in none of `sources`, by the same rule replies are held to."""
    allowed: set[str] = set()
    for piece in sources:
        allowed |= numbers_in(piece)
    return _sentence_unverified(text or "", allowed, free_up_to)


def guard_reply(
    text: str,
    facts: Iterable[dict[str, str]] = (),
    context: Iterable[str] = (),
    language: str = "en",
    max_sentences: int = 2,
    max_words: int = 35,
    heard: Iterable[str] = (),
) -> GuardResult:
    """Make a reply safe to speak.

    `facts` are the agent's [{label, value}] pairs. `context` is everything else
    the model was allowed to quote in this call: approved knowledge
    passages it searched, tool results, the opening line. `heard` is what the
    caller said: their numbers may be read back to them (a time, a phone
    number), but not in a sentence about money. A sentence that
    states a number from none of these is dropped and replaced with a line
    saying the team will confirm. Spelled-out numbers ("four thousand") are not
    caught; the prompt tells the model to use digits for that reason.
    """
    original = text or ""
    cleaned = clean(original)
    facts = list(facts)
    allowed: set[str] = set()
    for fact in facts:
        allowed |= numbers_in(str(fact.get("label", "")))
        allowed |= numbers_in(str(fact.get("value", "")))
    for piece in context:
        allowed |= numbers_in(piece)
    theirs: set[str] = set()
    for piece in heard:
        theirs |= numbers_in(piece)

    kept: list[str] = []
    unverified: list[str] = []
    for sentence in sentences(cleaned):
        bad = _sentence_unverified(sentence, allowed if _MONEY.search(sentence) else allowed | theirs)
        # Bind amounts and opening days to the *named* subject. Seeing a
        # number in some other field does not authorise this claim.
        lower = sentence.casefold()
        for fact in facts:
            label = str(fact.get("label") or "").casefold()
            value = str(fact.get("value") or "").casefold()
            topic = re.sub(r"\b(?:fees?|charges?|price|cost|rate|hours?)\b", "", label).strip()
            if not topic or not re.search(r"(?<!\w)" + re.escape(topic) + r"s?\b", lower):
                continue
            if _MONEY.search(sentence) and numbers_in(value):
                bad.extend(sorted(numbers_in(sentence) - numbers_in(value) - numbers_in(label)))
            if re.search(r"\bclosed\b", value) and re.search(r"\bopen\b", lower):
                bad.append("hours")
            if re.search(r"\bfree\b", lower) and _MONEY.search(value) and numbers_in(value) - {"0"}:
                bad.append("fee")
        bad = list(dict.fromkeys(bad))
        if bad:
            unverified.extend(bad)
        else:
            kept.append(sentence)
    if unverified:
        kept.append(line(CONFIRM_LATER, language))
    result = " ".join(kept)
    result, cut = shorten(result, max_sentences=max_sentences, max_words=max_words)
    if unverified and not result.endswith(line(CONFIRM_LATER, language)):
        # Shortening must never drop the "we will confirm" line.
        result = " ".join(sentences(result)[: max(0, max_sentences - 1)] + [line(CONFIRM_LATER, language)])
    return GuardResult(
        text=result,
        changed=result != original.strip(),
        unverified=unverified,
        shortened=cut,
    )


# Asking for a person, in the ways callers actually say it. A safety net for
# when the model answers instead of calling transfer_to_human.
_HUMAN_PHRASES = (
    # English and Hinglish
    "talk to a human", "talk to a person", "speak to a person", "speak to someone", "real person",
    "human being", "customer care", "your manager", "talk to someone", "connect me to",
    "insaan se baat", "kisi se baat", "manager se baat", "aadmi se baat", "banda se baat",
    # Hindi
    "इंसान से बात", "किसी से बात", "मैनेजर से बात", "असली व्यक्ति", "किसी आदमी से",
    # Telugu, Tamil, Kannada
    "మనిషితో మాట్లాడ", "మేనేజర్‌తో", "ఎవరితోనైనా మాట్లాడ",
    "மனிதரிடம் பேச", "மேனேஜரிடம்", "யாரிடமாவது பேச",
    "ಮನುಷ್ಯರ ಜೊತೆ ಮಾತನಾಡ", "ಮ್ಯಾನೇಜರ್ ಜೊತೆ", "ಯಾರಾದರೂ ಜೊತೆ ಮಾತನಾಡ",
)

# Stop-calling requests (TRAI: must be honoured on the call).
_OPT_OUT_PHRASES = (
    "don't call", "do not call", "stop calling", "never call", "remove my number",
    "call mat karo", "phone mat karo", "dobara call mat", "mat karna call",
    "कॉल मत करो", "फोन मत करो", "दोबारा कॉल मत", "कॉल मत करना",
    "కాల్ చేయవద్దు", "ఫోన్ చేయకండి", "அழைக்க வேண்டாம்", "போன் பண்ணாதீங்க",
    "ಕರೆ ಮಾಡಬೇಡಿ", "ಫೋನ್ ಮಾಡಬೇಡಿ",
)


def _contains(text: str, phrases: Iterable[str]) -> bool:
    low = (text or "").lower()
    return any(p in low for p in phrases)


def wants_a_person(caller_text: str) -> bool:
    return _contains(caller_text, _HUMAN_PHRASES)


def wants_no_more_calls(caller_text: str) -> bool:
    return _contains(caller_text, _OPT_OUT_PHRASES)


def safety_net(caller_text: str, tools_called: Iterable[str]) -> list[tuple[str, dict]]:
    """Tool calls to make when the caller clearly asked for something the model
    did not act on: a person, or no more calls. Returns (tool name, arguments)."""
    called = set(tools_called)
    actions: list[tuple[str, dict]] = []
    if wants_no_more_calls(caller_text) and "record_outcome" not in called:
        actions.append((
            "record_outcome",
            {"summary": "Asked not to be called again.", "outcome": "opted_out", "opt_out": True},
        ))
    elif wants_a_person(caller_text) and "transfer_to_human" not in called:
        actions.append(("transfer_to_human", {"reason": "Caller asked for a person."}))
    return actions
