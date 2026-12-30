"""Word search over passages: normalized words, common roots for Italian and English, BM25 and cosine ranking."""

from __future__ import annotations

import math
import re
import unicodedata
from array import array
from collections import Counter
from collections.abc import Sequence
from typing import Protocol

from .stemming import stem_english, stem_italian

# Marks that readers often leave out: Latin accents, Hebrew points, Arabic vowels.
_OPTIONAL_MARKS_RE = re.compile(r"[\u0300-\u036f\u0591-\u05c7\u064b-\u065f\u0670]")
# Scripts whose vowel signs are separate characters that `\w` does not include.
_WORD_RE = re.compile(r"[\w\u0900-\u0963\u0966-\u0dff\u0e00-\u0eff\u1000-\u109f\u1780-\u17d3]+")
_GROUPED_NUMBER_RE = re.compile(r"(?<![\w.,])\d{1,3}(?:([.,'\u2019\u00a0\u202f])\d{3})(?:\1\d{3})*(?!\d)")
# Written without spaces between words, so they are searched by pairs of characters.
_UNSPACED_RE = re.compile(r"[\u0e00-\u0eff\u1000-\u109f\u1780-\u17d3\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+")

_FUNCTION_WORDS = """
a ad ai agli al alla alle allo all anche avere aveva c che chi ci col come con cosa cui d da dagli dai dal dall dalla
dalle dallo degli dei del dell della delle dello deve di dove e ed essere era erano fra gli ha hanno ho i il in io
l la le lei lo loro lui ma mi mia mio ne negli nei nel nell nella nelle nello noi non nostra nostro o od per perche
piu puo quale quali quando quanta quante quanti quanto quella quelle quelli quello questa queste questi questo qui
se sei si sia siamo sono sta su sua sue sugli sui sul sull sulla sulle sullo suo suoi tra tu tuo un una uno v vi voi
about after an and any are as at be been before being between both but by can could did do does each for from had has
have he her here him his how if into is it its me more most my no nor not of off on or our out over own s she should
so some such t than that the their them then there these they this those through to under until up very was we were
what when where which while who whom why with would you your
"""
_STOPWORDS = frozenset(_FUNCTION_WORDS.split())


# Reciprocal rank fusion, and how many passages each list may propose. The usual constant, 60, suits collections of
# thousands of documents: with few documents it lets passages mediocre in both lists pass one that is first in a single list.
_RRF_K = 1
_RRF_DEPTH = 20


class Searchable(Protocol):
    tf: Counter[str]
    length: int
    vector: array[float] | None


def _fold(text: str) -> str:
    if text.isascii():
        return text.lower()
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return unicodedata.normalize("NFC", _OPTIONAL_MARKS_RE.sub("", decomposed))


def _forms(word: str) -> tuple[str, ...]:
    """Return what a word is searched by: its Italian and English roots, equal for words that do not vary."""
    plain = _fold(word)
    if _UNSPACED_RE.search(plain):
        parts = [part for part in re.split(f"({_UNSPACED_RE.pattern})", plain) if part]
        pairs = [
            pair
            for part in parts
            for pair in ([part[i : i + 2] for i in range(max(1, len(part) - 1))] if _UNSPACED_RE.match(part) else [part])
        ]
        return tuple(pairs)
    if plain in _STOPWORDS:
        return ()
    if len(plain) < 3 or not plain.isalpha():
        return (plain,)
    # The Italian endings depend on accents, so they are removed only after finding the root.
    return tuple(dict.fromkeys((_fold(stem_italian(word)), stem_english(plain))))


def tokenize(text: str, known: dict[str, tuple[str, ...]] | None = None) -> list[str]:
    """
    Return the search terms of a text, the same way for documents and questions.

    `known` remembers the words already seen while indexing one document. It belongs to the caller on purpose: a
    shared cache would keep the words of confidential documents after they are cleared.
    """
    known = {} if known is None else known
    text = _GROUPED_NUMBER_RE.sub(lambda m: re.sub(r"\D", "", m.group()), text or "")
    text = unicodedata.normalize("NFKC", text).casefold()
    terms: list[str] = []
    for word in _WORD_RE.findall(text):
        forms = known.get(word)
        if forms is None:
            forms = known[word] = _forms(word)
        terms += forms
    return terms


def rank[T: Searchable](chunks: Sequence[T], query: str) -> list[tuple[float, T]]:
    """Return the passages that share a word with the question, best first: BM25 with TF-IDF cosine similarity."""
    query_tf = Counter(tokenize(query))
    if not chunks or not query_tf:
        return []
    total = len(chunks)
    average_length = sum(max(1, chunk.length) for chunk in chunks) / total
    df: Counter[str] = Counter()
    for chunk in chunks:
        df.update(chunk.tf.keys())

    idf = {term: math.log((total + 1.0) / (count + 1.0)) + 1.0 for term, count in df.items()}
    unseen = math.log(total + 1.0) + 1.0
    query_weights = {term: (1.0 + math.log(count)) * idf.get(term, unseen) for term, count in query_tf.items()}
    query_norm = math.sqrt(sum(weight * weight for weight in query_weights.values()))

    k1, b = 1.5, 0.75
    found: list[tuple[float, float, T]] = []
    for chunk in chunks:
        shared = [term for term in query_tf if term in chunk.tf]
        if not shared:
            continue
        length_factor = k1 * (1.0 - b + b * (max(1, chunk.length) / average_length))
        bm25 = dot = 0.0
        for term in shared:
            count = chunk.tf[term]
            rarity = math.log(1.0 + (total - df[term] + 0.5) / (df[term] + 0.5))
            bm25 += rarity * (count * (k1 + 1.0) / (count + length_factor)) * (1.0 + 0.1 * (query_tf[term] - 1))
            dot += (1.0 + math.log(count)) * idf[term] * query_weights[term]
        norm = math.sqrt(sum(((1.0 + math.log(count)) * idf[term]) ** 2 for term, count in chunk.tf.items()))
        found.append((bm25, dot / (norm * query_norm), chunk))

    best = max((bm25 for bm25, _, _ in found), default=0.0) or 1.0
    ranked = [(0.65 * (bm25 / best) + 0.35 * cosine, chunk) for bm25, cosine, chunk in found]
    ranked.sort(key=lambda item: item[0], reverse=True)
    return ranked


def rank_by_vector[T: Searchable](chunks: Sequence[T], vector: array[float]) -> list[tuple[float, T]]:
    """Return the passages closest in meaning, best first. Some passage is always the closest, even if unrelated."""
    question = vector.tolist()
    ranked = [
        (math.sumprod(question, chunk.vector), chunk)
        for chunk in chunks
        if chunk.vector is not None and len(chunk.vector) == len(question)
    ]
    ranked.sort(key=lambda item: item[0], reverse=True)
    return ranked


def fuse[T](by_words: list[tuple[float, T]], by_meaning: list[tuple[float, T]]) -> list[tuple[float, T, str]]:
    """Merge two rankings by position, because their scores cannot be compared. Ties go to the word search."""
    merged: dict[int, tuple[float, T, str]] = {}
    for name, ranking in (("words", by_words), ("meaning", by_meaning)):
        for position, (_, chunk) in enumerate(ranking[:_RRF_DEPTH], start=1):
            score, _, found_by = merged.get(id(chunk), (0.0, chunk, ""))
            merged[id(chunk)] = (score + 1.0 / (_RRF_K + position), chunk, "both" if found_by else name)
    return sorted(merged.values(), key=lambda item: item[0], reverse=True)
