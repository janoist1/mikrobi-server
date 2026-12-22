"""Rank phrase hints for one scope.

Normalization, length rules and ranking are ported from
main/xiaozhi-server/core/providers/asr/phrases.py of xiaozhi-esp32-server at
d1aba69bfca30668470611f6495ef3b90a7ada32 (provenance record asr-phrase-rules).
Scoped inputs are new. That source is under these terms:

MIT License

Copyright (c) 2025 xinnan-tech

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from unicodedata import normalize

from mikrobi.identity.principals import Redacted, Scope

MAX_PHRASES = 300
# Placeholders such as "<name>" or "one ..." are not speech.
PLACEHOLDER = frozenset("<>{}[]…")
EDGE = " .,!?"


@dataclass(frozen=True, slots=True, repr=False)
class Source(Redacted):
    """Hints of one origin. Only product vocabulary that names nobody may state None as
    its scope. There is no default, so a forgotten scope cannot make private phrases shared."""

    priority: int
    phrases: tuple[str, ...]
    scope: Scope | None


@dataclass(frozen=True, slots=True, repr=False)
class PhraseSet(Redacted):
    """Usable only in a session with exactly this scope. Without a scope it is shared vocabulary."""

    scope: Scope | None
    phrases: tuple[str, ...] = ()


def _clean(value: str) -> str:
    return normalize("NFC", " ".join(value.split()))


def _key(phrase: str) -> str:
    return phrase.strip(EDGE).casefold()


def _fits(phrase: str) -> bool:
    # Control characters and lone surrogates would break or truncate a native string.
    if not PLACEHOLDER.isdisjoint(phrase) or "..." in phrase or not phrase.isprintable():
        return False
    return 2 <= len(phrase) <= 50 and len(phrase.split()) <= 6


def rank(
    scope: Scope | None,
    sources: Iterable[Source],
    *,
    limit: int = MAX_PHRASES,
    misheard: Iterable[str] = (),
) -> PhraseSet:
    """Higher priority first, then input order. The first spelling of a duplicate wins.

    `misheard` lists known recognition mistakes. Boosting one would make it win. A source of
    another scope is a caller error, so the whole set is refused rather than filtered.
    """
    if type(limit) is not int or not 0 <= limit <= MAX_PHRASES:
        raise ValueError("invalid phrase limit")
    ordered = sorted(sources, key=lambda source: source.priority, reverse=True)
    if any(source.scope is not None and source.scope != scope for source in ordered):
        raise ValueError("phrase source belongs to another scope")
    seen = {"", *(_key(_clean(value)) for value in misheard)}
    ranked: list[str] = []
    for phrase in (_clean(value) for source in ordered for value in source.phrases):
        if len(ranked) == limit:
            break
        if _fits(phrase) and (key := _key(phrase)) not in seen:
            seen.add(key)
            ranked.append(phrase)
    return PhraseSet(scope, tuple(ranked))
