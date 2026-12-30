"""Split the text of a document into passages without cutting a personal datum or a secret in two."""

from __future__ import annotations

import bisect
import re
from dataclasses import dataclass
from itertools import pairwise

from ..prompt_firewall import redact_text
from .documents import DocumentLimits, ExtractedDocument, too_large

# Also the ceiling for a passage kept whole because it holds one long secret, such as a private key.
MAX_PASSAGE_CHARS = 20_000
_CHARS_PER_WORD = 10
_MAX_PIECE_CHARS = 200
_NEAR = 400
_NEAR_PRIVATE_KEY = 8_000
_KEY_LINE = 60

_WORD_RE = re.compile(rf"\S{{1,{_MAX_PIECE_CHARS}}}")
_LINE_RE = re.compile(r"[^\n]+")
_DIGITS_RE = re.compile(r"\d+")


@dataclass(frozen=True)
class Passage:
    """A slice of a page: `start` is its position there, lines are counted from 1 and only for plain text."""

    page: int
    start: int
    text: str
    heading: str | None
    line_start: int | None = None
    line_end: int | None = None


def _pieces(text: str, by_line: bool, max_chars: int) -> list[tuple[int, int]]:
    """Return the slices that are never divided: words, or whole lines unless a line is too long."""
    if not by_line:
        return [m.span() for m in _WORD_RE.finditer(text)]
    pieces: list[tuple[int, int]] = []
    for line in _LINE_RE.finditer(text):
        if line.end() - line.start() > max_chars:
            pieces += [m.span() for m in _WORD_RE.finditer(text, line.start(), line.end())]
        elif not line.group().isspace():
            pieces.append(line.span())
    return pieces


class _SafeCuts:
    """Tell whether the filter would still recognize everything around a cut."""

    def __init__(self, text: str) -> None:
        self._text = text
        self._known: dict[int, bool] = {}

    def is_safe(self, position: int) -> bool:
        if position not in self._known:
            # Only a private key is long, and looking that far around every cut would be slow. The cut may also fall
            # inside its first or last line.
            in_key = (
                self._text.rfind("-----BEGIN ", max(0, position - _NEAR_PRIVATE_KEY), position + _KEY_LINE) >= 0
                and self._text.find("-----END ", max(0, position - _KEY_LINE), position + _NEAR_PRIVATE_KEY) >= 0
            )
            reach = _NEAR_PRIVATE_KEY if in_key else _NEAR
            before = self._text[max(0, position - reach) : position]
            after = self._text[position : position + reach]
            whole, counts = redact_text(before + after)
            # Digits are ignored because placeholders may be numbered, separately in the two halves.
            self._known[position] = not any(counts.values()) or _DIGITS_RE.sub("", whole) == _DIGITS_RE.sub(
                "", redact_text(before)[0] + redact_text(after)[0]
            )
        return self._known[position]


def _spans(text: str, by_line: bool, target_words: int, overlap_words: int) -> list[tuple[int, int]]:
    max_chars = min(MAX_PASSAGE_CHARS, target_words * _CHARS_PER_WORD)
    pieces = _pieces(text, by_line, max_chars)
    words = [len(text[start:end].split()) for start, end in pieces] if by_line else [1] * len(pieces)
    cuts = _SafeCuts(text)
    spans: list[tuple[int, int]] = []
    first = 0
    while first < len(pieces):
        start = pieces[first][0]
        end = first + 1
        count = words[first]
        while end < len(pieces) and count + words[end] <= target_words and pieces[end][1] - start <= max_chars:
            count += words[end]
            end += 1
        if end < len(pieces):
            shorter = (cut for cut in range(end, first, -1) if cuts.is_safe(pieces[cut - 1][1]))
            longer = (
                cut
                for cut in range(end + 1, len(pieces) + 1)
                if pieces[cut - 1][1] - start <= MAX_PASSAGE_CHARS and cuts.is_safe(pieces[cut - 1][1])
            )
            end = next(shorter, None) or next(longer, end)
        spans.append((start, pieces[end - 1][1]))
        if end >= len(pieces):
            break
        overlap = (1 if end - first > 2 else 0) if by_line else min(overlap_words, end - first - 1)
        first = next((at for at in range(end - overlap, end) if cuts.is_safe(pieces[at][0])), end)
    return spans


def split_document(
    document: ExtractedDocument, *, target_words: int, overlap_words: int, limits: DocumentLimits
) -> list[Passage]:
    """Return the passages of a document, in order."""
    passages: list[Passage] = []
    for number, text in enumerate(document.pages, start=1):
        line_starts = [0, *(m.end() for m in re.finditer("\n", text))] if document.by_line else []
        headings = [m.start() for m in re.finditer(r"^[ \t]*#", text, re.MULTILINE)]
        for start, end in _spans(text, document.by_line, target_words, overlap_words):
            if len(passages) >= limits.chunks:
                raise too_large("too_many_chunks", f"This document makes more than {limits.chunks:,} passages.")
            near = bisect.bisect_left(headings, start)
            heading = None
            if near < len(headings) and headings[near] < end:
                heading = text[headings[near] : headings[near] + 200].split("\n", 1)[0].strip().lstrip("#").strip()[:120] or None
            passages.append(
                Passage(
                    page=number,
                    start=start,
                    text=text[start:end],
                    heading=heading,
                    line_start=bisect.bisect_right(line_starts, start) if document.by_line else None,
                    line_end=bisect.bisect_right(line_starts, end - 1) if document.by_line else None,
                )
            )
    return passages


def join_passages(passages: list[Passage]) -> str:
    """Rebuild the text of a page from its passages, which overlap or leave out only blank space."""
    if not passages:
        return ""
    parts = [passages[0].text]
    for previous, current in pairwise(passages):
        gap = current.start - (previous.start + len(previous.text))
        parts.append(current.text[-gap:] if gap < 0 else "\n" * bool(gap) + current.text)
    return "".join(parts)
