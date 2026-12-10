"""Load the business FAQ and find the entries most relevant to a question.

Plain keyword overlap weighted by IDF: no embeddings, no extra service to fail.
The same search serves the prompt context and the last-resort FAQ fallback.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path

STOPWORDS = set(
    "a an and are as at be by can do does for from have how i if in is it me my of on or "
    "our the to was we what when where which who why will with you your".split()
)


def _tokens(text: str) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9]+", text.lower()) if t not in STOPWORDS and len(t) > 1]


@dataclass(frozen=True)
class FaqEntry:
    question: str
    answer: str


class Faq:
    def __init__(self, entries: list[FaqEntry]):
        self.entries = entries
        self._docs = [set(_tokens(e.question + " " + e.answer)) for e in entries]
        self._qdocs = [set(_tokens(e.question)) for e in entries]
        n = len(entries) or 1
        df: dict[str, int] = {}
        for doc in self._docs:
            for tok in doc:
                df[tok] = df.get(tok, 0) + 1
        self._idf = {tok: math.log(1 + n / count) for tok, count in df.items()}

    @classmethod
    def load(cls, path: Path) -> "Faq":
        """Parse `## question` headings, each followed by its answer paragraph(s)."""
        entries: list[FaqEntry] = []
        question, lines = None, []
        for raw in path.read_text(encoding="utf-8").splitlines():
            if raw.startswith("## "):
                if question:
                    entries.append(FaqEntry(question, " ".join(lines).strip()))
                question, lines = raw[3:].strip(), []
            elif question and raw.strip():
                lines.append(raw.strip())
        if question:
            entries.append(FaqEntry(question, " ".join(lines).strip()))
        return cls(entries)

    def search(self, query: str, k: int = 3) -> list[tuple[float, FaqEntry]]:
        q = set(_tokens(query))
        scored = []
        for entry, doc, qdoc in zip(self.entries, self._docs, self._qdocs):
            # Words that appear in the question heading count double.
            score = sum(self._idf.get(t, 0.0) * (2.0 if t in qdoc else 1.0) for t in q & doc)
            if score > 0:
                scored.append((score, entry))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return scored[:k]
