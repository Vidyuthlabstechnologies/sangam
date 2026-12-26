"""Finding the right passage of a business's information during a call.

Plain BM25 over short passages, in memory. A business's knowledge is a few
pages at most, so this answers in under a millisecond with no index service,
and it works in every Indian script because it only splits on spaces and
punctuation. Swap in embeddings only if real calls show it missing answers.
"""
from __future__ import annotations

import math
import re
from collections import Counter

_TOKEN = re.compile(r"[\w\u0900-\u0DFF]+", re.UNICODE)
PASSAGE_CHARS = 450


def tokens(text: str) -> list[str]:
    return [t.lower() for t in _TOKEN.findall(text or "")]


def passages(text: str, size: int = PASSAGE_CHARS) -> list[str]:
    """Split on blank lines, then pack paragraphs into passages of about `size` characters."""
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n|\n(?=[-•*] )", text or "") if p.strip()]
    out: list[str] = []
    current = ""
    for para in paragraphs:
        if len(para) > size:
            if current:
                out.append(current)
                current = ""
            sentences = re.split(r"(?<=[.?!।])\s+", para)
            chunk = ""
            for s in sentences:
                if chunk and len(chunk) + len(s) > size:
                    out.append(chunk)
                    chunk = ""
                chunk = f"{chunk} {s}".strip()
            if chunk:
                out.append(chunk)
            continue
        if current and len(current) + len(para) > size:
            out.append(current)
            current = ""
        current = f"{current}\n{para}".strip()
    if current:
        out.append(current)
    return out


class KnowledgeIndex:
    def __init__(self, docs: list[str], k1: float = 1.4, b: float = 0.75):
        self.docs = docs
        self.k1 = k1
        self.b = b
        self.tf = [Counter(tokens(d)) for d in docs]
        self.lengths = [sum(c.values()) for c in self.tf]
        self.avg = (sum(self.lengths) / len(docs)) if docs else 0.0
        df: Counter[str] = Counter()
        for c in self.tf:
            df.update(c.keys())
        n = len(docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    @classmethod
    def build(cls, knowledge: str, facts: list[dict[str, str]] | None = None) -> KnowledgeIndex:
        docs = [f"{f.get('label', '')}: {f.get('value', '')}" for f in facts or [] if f.get("value")]
        docs += passages(knowledge)
        return cls(docs)

    def search(self, query: str, k: int = 3) -> list[str]:
        q = tokens(query)
        if not q or not self.docs:
            return []
        scored = []
        for i, tf in enumerate(self.tf):
            score = 0.0
            for t in q:
                f = tf.get(t)
                if not f:
                    continue
                norm = 1 - self.b + self.b * (self.lengths[i] / self.avg if self.avg else 1)
                score += self.idf.get(t, 0.0) * f * (self.k1 + 1) / (f + self.k1 * norm)
            if score > 0:
                scored.append((score, i))
        scored.sort(reverse=True)
        return [self.docs[i] for _, i in scored[:k]]
