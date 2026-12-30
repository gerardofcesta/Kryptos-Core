"""
Reduce Italian and English words to a common root, so that "documenti" finds "documento".

Written from the public descriptions of the Snowball algorithms (Italian stemmer and English "Porter2" stemmer;
address in THIRD_PARTY_NOTICES.md); no code was copied.
"""

from __future__ import annotations

import re

_IT_VOWELS = "aeiouàèìòù"
_IT_ACUTE = str.maketrans("áéíóú", "àèìòù")
_IT_PRONOUN_RE = re.compile(
    r"(?:gliel[aeio]|gliene|sene|[mtcv]e(?:l[aeio]|ne)|gli|ci|l[aeio]|mi|ne|si|ti|vi)$"
)
_IT_VERB_RE = re.compile(
    "(?:erebbero|irebbero|assero|assimo|eranno|erebbe|eremmo|ereste|eresti|essero|iranno|irebbe|iremmo|ireste|iresti|"
    "iscano|iscono|issero|arono|avamo|avano|avate|eremo|erete|erono|evamo|evano|evate|iremo|irete|irono|ivamo|ivano|"
    "ivate|ammo|ando|asse|assi|emmo|enda|ende|endi|endo|erai|erei|Yamo|iamo|immo|irai|irei|isca|isce|isci|isco|ano|"
    "are|ata|ate|ati|ato|ava|avi|avo|erà|ere|erò|ete|eva|evi|evo|irà|ire|irò|ita|ite|iti|ito|iva|ivi|ivo|ono|uta|ute|"
    "uti|uto|ar|ir)$"
)
_IT_SUFFIXES: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (kind, re.compile(f"(?:{endings})$"))
    for kind, endings in (
        ("plain", "atric[ei]|[ai]bil[ei]|mente|ich[ei]|anz[ae]|ant[ei]|ism[oi]|ist[aeiàèì]|ic[oiae]|os[oiae]"),
        ("azione", "azion[ei]|ator[ei]"),
        ("logia", "logi[ae]"),
        ("uzione", "u[zs]ion[ei]"),
        ("enza", "enz[ae]"),
        ("amento", "[ai]ment[oi]"),
        ("amente", "amente"),
        ("ita", "ità"),
        ("ivo", "iv[oiae]"),
    )
)


def _regions(word: str, vowels: str, start: int = 0) -> tuple[int, int]:
    """Return where R1 and R2 begin: after the first consonant that follows a vowel, and again from there."""
    found = []
    for _ in range(2):
        while start < len(word) and word[start] not in vowels:
            start += 1
        while start < len(word) and word[start] in vowels:
            start += 1
        start = min(len(word), start + 1)
        found.append(start)
    return found[0], found[1]


def _italian_rv(word: str) -> int:
    if len(word) < 3:
        return len(word)
    if word[1] not in _IT_VOWELS:
        rest = range(2, len(word))
        return next((i + 1 for i in rest if word[i] in _IT_VOWELS), len(word))
    if word[0] in _IT_VOWELS:
        return next((i + 1 for i in range(2, len(word)) if word[i] not in _IT_VOWELS), len(word))
    return 3


def _italian_suffix(word: str, rv: int, r1: int, r2: int) -> str:
    """Step 1: remove a noun, adjective or adverb ending. Return the word unchanged when none applies."""
    best: tuple[str, int] | None = None
    for kind, pattern in _IT_SUFFIXES:
        match = pattern.search(word)
        if match and (best is None or match.start() < best[1]):
            best = kind, match.start()
    if best is None:
        return word
    kind, at = best

    def also(stem: str, *endings: str) -> str:
        for ending in endings:
            if stem.endswith(ending) and len(stem) - len(ending) >= r2:
                return stem[: -len(ending)]
        return stem

    if at < {"amento": rv, "amente": r1}.get(kind, r2):
        return word
    stem = word[:at]
    if kind == "azione":
        return also(stem, "ic")
    if kind == "logia":
        return stem + "log"
    if kind == "uzione":
        return stem + "u"
    if kind == "enza":
        return stem + "ente"
    if kind == "amente":
        shorter = also(stem, "iv")
        return also(shorter, "at") if shorter != stem else also(stem, "abil", "os", "ic")
    if kind == "ita":
        return also(stem, "abil", "ic", "iv")
    if kind == "ivo":
        shorter = also(stem, "at")
        return also(shorter, "ic") if shorter != stem else stem
    return stem


def stem_italian(word: str) -> str:
    """Return the root of a lowercase Italian word."""
    word = re.sub(r"(?<=q)u", "U", word.translate(_IT_ACUTE))
    word = re.sub(
        f"(?<=[{_IT_VOWELS}])[ui](?=[{_IT_VOWELS}])", lambda m: {"u": "U", "i": "Y"}[m.group()], word
    )
    rv = _italian_rv(word)
    r1, r2 = _regions(word, _IT_VOWELS)

    if pronoun := _IT_PRONOUN_RE.search(word):
        before = word[: pronoun.start()]
        if before.endswith(("ando", "endo")) and len(before) - 4 >= rv:
            word = before
        elif before.endswith(("ar", "er", "ir")) and len(before) - 2 >= rv:
            word = before + "e"

    shorter = _italian_suffix(word, rv, r1, r2)
    if shorter == word and (verb := _IT_VERB_RE.search(word, rv)):
        shorter = word[: verb.start()]
    word = shorter

    if len(word) > rv and word[-1] in "aeioàèìò":
        word = word[:-1]
        if len(word) > rv and word[-1] in "iY":
            word = word[:-1]
    if word.endswith(("ch", "gh")) and len(word) - 2 >= rv:
        word = word[:-1]
    return word.lower()


_EN_VOWELS = "aeiouy"
_EN_SPECIAL = {
    "skis": "ski", "skies": "sky", "dying": "die", "lying": "lie", "tying": "tie", "idly": "idl", "gently": "gentl",
    "ugly": "ugli", "early": "earli", "only": "onli", "singly": "singl", "sky": "sky", "news": "news", "howe": "howe",
    "atlas": "atlas", "cosmos": "cosmos", "bias": "bias", "andes": "andes",
}  # fmt: skip
_EN_AFTER_1A = frozenset({"inning", "outing", "canning", "herring", "earring", "proceed", "exceed", "succeed"})
_EN_STEP2 = (
    ("ization", "ize"), ("ational", "ate"), ("fulness", "ful"), ("ousness", "ous"), ("iveness", "ive"),
    ("tional", "tion"), ("biliti", "ble"), ("lessli", "less"), ("entli", "ent"), ("ation", "ate"), ("alism", "al"),
    ("aliti", "al"), ("ousli", "ous"), ("iviti", "ive"), ("fulli", "ful"), ("enci", "ence"), ("anci", "ance"),
    ("abli", "able"), ("izer", "ize"), ("ator", "ate"), ("alli", "al"), ("bli", "ble"), ("ogi", "og"), ("li", ""),
)  # fmt: skip
_EN_STEP3 = (
    ("ational", "ate"), ("tional", "tion"), ("alize", "al"), ("icate", "ic"), ("iciti", "ic"), ("ative", ""),
    ("ical", "ic"), ("ness", ""), ("ful", ""),
)  # fmt: skip
_EN_STEP4 = (
    "ement", "ance", "ence", "able", "ible", "ment", "ant", "ent", "ism", "ate", "iti", "ous", "ive", "ize", "ion",
    "al", "er", "ic",
)  # fmt: skip


def _ends_in_short_syllable(word: str) -> bool:
    if len(word) == 2:
        return word[0] in _EN_VOWELS and word[1] not in _EN_VOWELS
    return (
        len(word) > 2
        and word[-1] not in _EN_VOWELS + "wxY"
        and word[-2] in _EN_VOWELS
        and word[-3] not in _EN_VOWELS
    )


def _english_step1(word: str, r1: int) -> str:
    if word.endswith("sses"):
        word = word[:-2]
    elif word.endswith(("ied", "ies")):
        word = word[:-2] if len(word) > 4 else word[:-1]
    elif word.endswith("s") and not word.endswith(("us", "ss")) and any(c in _EN_VOWELS for c in word[:-2]):
        word = word[:-1]
    if word in _EN_AFTER_1A:
        return word

    if word.endswith(("eed", "eedly")):
        at = len(word) - (3 if word.endswith("eed") else 5)
        word = word[: at + 2] if at >= r1 else word
    elif (ending := re.search(r"(?:ingly|edly|ing|ed)$", word)) and any(
        c in _EN_VOWELS for c in word[: ending.start()]
    ):
        word = word[: ending.start()]
        if word.endswith(("at", "bl", "iz")):
            word += "e"
        elif word.endswith(("bb", "dd", "ff", "gg", "mm", "nn", "pp", "rr", "tt")):
            word = word[:-1]
        elif len(word) <= r1 and _ends_in_short_syllable(word):
            word += "e"
    if len(word) > 2 and word[-1] in "yY" and word[-2] not in _EN_VOWELS:
        word = word[:-1] + "i"
    return word


def _english_steps_2_to_5(word: str, r1: int, r2: int) -> str:
    for ending, new in _EN_STEP2:
        if word.endswith(ending):
            at = len(word) - len(ending)
            allowed = (ending != "ogi" or word[at - 1] == "l") and (ending != "li" or word[at - 1] in "cdeghkmnrt")
            if at >= r1 and allowed:
                word = word[:at] + new
            break
    for ending, new in _EN_STEP3:
        if word.endswith(ending):
            at = len(word) - len(ending)
            if at >= (r2 if ending == "ative" else r1):
                word = word[:at] + new
            break
    for ending in _EN_STEP4:
        if word.endswith(ending):
            at = len(word) - len(ending)
            if at >= r2 and (ending != "ion" or word[at - 1] in "st"):
                word = word[:at]
            break
    if word.endswith("e"):
        at = len(word) - 1
        if at >= r2 or (at >= r1 and not _ends_in_short_syllable(word[:-1])):
            word = word[:-1]
    elif word.endswith("ll") and len(word) - 1 >= r2:
        word = word[:-1]
    return word


def stem_english(word: str) -> str:
    """Return the root of a lowercase English word."""
    if len(word) < 3:
        return word
    if word in _EN_SPECIAL:
        return _EN_SPECIAL[word]
    word = re.sub(rf"^y|(?<=[{_EN_VOWELS}])y", "Y", word)
    prefix = re.match(r"gener|commun|arsen", word)
    r1, r2 = _regions(word, _EN_VOWELS)
    if prefix:
        r1 = prefix.end()
        r2 = _regions(word, _EN_VOWELS, r1)[0]
    word = _english_step1(word, r1)
    if word not in _EN_AFTER_1A:
        word = _english_steps_2_to_5(word, r1, r2)
    return word.lower()
