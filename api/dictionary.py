"""Dictionary pages: matching headwords, their counts, and bounded evidence for each one.

The publisher stores what an entry shows next to its headword. Only the example sentences
are read from the corpus tables.
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from api.layout import TIER_SOURCE, TOKEN_SOURCE, TRIGRAM
from api.lookup import Match, Position, ScopeCatalog, Selection, holds_needle, sentence_summaries
from api.search import match_snippet, spelling

MEANING_LIMIT = 12
PRONUNCIATION_LIMIT = 8
VARIANT_LIMIT = 8
EXAMPLE_LIMIT = 2
VALUE_MAX_CHARS = 320
# Definitions can fill all 12 meanings of a common word. Up to four word and morpheme
# glosses, such as case labels, go after the first eight.
_GLOSS_POSITION = 8
_GLOSS_COUNT = 4


@dataclass
class _Entry:
    """One headword's evidence. Dictionaries keep first-seen order without repeats."""

    headword: str
    counts: dict[str, Any] = field(default_factory=dict)
    meanings: dict[tuple[str, str], None] = field(default_factory=dict)
    pronunciations: list[str] = field(default_factory=list)
    variants: list[str] = field(default_factory=list)
    corpus_ids: list[str] = field(default_factory=list)
    sentences: dict[int, None] = field(default_factory=dict)

    @property
    def examples(self) -> list[int]:
        return sorted(list(self.sentences)[:EXAMPLE_LIMIT])


def _by_frequency(counts: Counter[str]) -> list[str]:
    return sorted(counts, key=lambda value: (-counts[value], len(value), value))


class DictionaryReader:
    """Read one page of headwords and their evidence over a single connection."""

    def __init__(
        self,
        connection: sqlite3.Connection,
        match: Match,
        selection: Selection,
        catalog: ScopeCatalog,
        translation_language: str | None,
    ) -> None:
        self.connection = connection
        self.match = match
        self.selection = selection
        self.catalog = catalog
        self.language = translation_language or None
        # Every headword table has a scope column, so one clause narrows all of them.
        self.scoped = f" AND {selection.in_scopes('e.scope')}" if selection.narrowed else ""

    def headwords(self, *, limit: int, after: Position) -> list[tuple[Position, str]]:
        """Return matching headwords: exact matches, then the others, the most common first."""
        found: list[tuple[Position, str]] = []
        tiers = (0,) if self.match.mode == "exact" else (0, 1)
        for tier in tiers[after[0] :]:
            rows = self._tier(tier, limit - len(found), after[1] if tier == after[0] else 0)
            found.extend(((tier, row["key"]), row["headword"]) for row in rows)
            if len(found) == limit:
                break
        return found

    def _tier(self, tier: int, limit: int, after: int) -> list[sqlite3.Row]:
        """Read exact matches, or the others, in key order and no further than the page needs."""
        selection = self.selection
        match = self.match if tier else self.match.exactly()
        bounds = (max(selection.first_headword, after + 1), selection.last_headword)
        reverse = match.direction == "translation"
        conditions: list[str] = []
        parameters: list[object]
        if reverse or (match.mode != "exact" and len(match.needle) >= TRIGRAM):
            table, expression = match.index("gloss" if reverse else "headword", self.catalog)
            source = f"{table} found CROSS JOIN headwords h ON h.key = found.rowid"
            conditions += [f"{table} MATCH ?", "found.rowid BETWEEN ? AND ?"]
            parameters, order = [expression, *bounds], "found.rowid"
        elif match.mode == "exact":
            source, order = "headwords h", "h.key"
            conditions += ["h.language = ?", "h.headword = ?", "h.key BETWEEN ? AND ?"]
            parameters = [selection.language, match.query, *bounds]
        else:
            # Too short for the index, and so common that a page fills quickly in key order.
            source, order = "headwords h", "h.key"
            place = "= 1" if match.mode == "prefix" else "> 0"
            conditions += ["h.key BETWEEN ? AND ?", f"instr(h.headword, ?) {place}"]
            parameters = [*bounds, match.query]
        if not reverse:
            # Values found only as complete sentences are searchable but are not headwords.
            conditions.append(
                f"EXISTS (SELECT 1 FROM headword_forms e WHERE e.headword = h.key{self.scoped})"
            )
            if tier:
                conditions.append("h.headword <> ?")
                parameters.append(match.query)
        else:
            gloss = (
                "EXISTS (SELECT 1 FROM headword_glosses e "
                f"WHERE e.headword = h.key{self.scoped} AND {{}}"
                " AND (? IS NULL OR e.xml_lang = ?))"
            )
            if selection.narrowed:
                conditions.append(gloss.format(holds_needle("e.value")))
                parameters += [match.needle, self.language, self.language]
            if tier:
                conditions.append("NOT " + gloss.format("e.value = ?"))
                parameters += [match.query, self.language, self.language]
        return self.connection.execute(
            f"SELECT h.key, h.headword FROM {source} WHERE {' AND '.join(conditions)} "
            f"ORDER BY {order} LIMIT ?",
            (*parameters, limit),
        ).fetchall()

    def items(
        self, headwords: Sequence[tuple[Position, str]], language_id: str
    ) -> list[dict[str, Any]]:
        entries = [self._read(key, headword) for (_, key), headword in headwords]
        keys = sorted({key for entry in entries for key in entry.examples})
        summaries = sentence_summaries(self.connection, keys, self.match.query)
        examples = dict(zip(keys, summaries, strict=True))
        return [
            {
                "id": f"lex:{language_id}:{entry.headword}",
                "language_id": language_id,
                "headword": entry.headword,
                **entry.counts,
                **self._summarize(entry, examples),
            }
            for entry in entries
        ]

    def _read(self, key: int, headword: str) -> _Entry:
        entry = _Entry(headword)
        variants: Counter[str] = Counter()
        corpora: Counter[str] = Counter()
        for row in self.connection.execute(
            "SELECT e.scope, e.display, e.occurrences FROM headword_forms e "
            f"WHERE e.headword = ?{self.scoped}",
            (key,),
        ):
            variants[spelling(row["display"])] += row["occurrences"]
            corpora[self.catalog.corpus_ids[row["scope"]]] += row["occurrences"]
        entry.variants, entry.corpus_ids = _by_frequency(variants), _by_frequency(corpora)
        entry.counts = {
            "display_form": entry.variants[0],
            "occurrences": variants.total(),
            "variant_count": len(variants),
        }
        self._add_meanings(key, entry, self.language)
        if not entry.meanings and self.match.direction == "formosan":
            # Most words have meanings in Chinese only, so an English reader still sees those.
            self._add_meanings(key, entry, None)
        spoken: Counter[str] = Counter()
        for row in self.connection.execute(
            "SELECT e.text, e.occurrences FROM headword_pronunciations e "
            f"WHERE e.headword = ?{self.scoped}",
            (key,),
        ):
            spoken[row["text"]] += row["occurrences"]
        entry.pronunciations = _by_frequency(spoken)
        # Prefer sentences with the headword as a word over those with it as a morpheme.
        for source in (TOKEN_SOURCE, TIER_SOURCE):
            if len(entry.sentences) <= EXAMPLE_LIMIT:
                entry.sentences.update(
                    (row["sentence"], None)
                    for row in self.connection.execute(
                        "SELECT e.sentence FROM headword_sentences e "
                        f"WHERE e.headword = ? AND e.source & {source}{self.scoped} "
                        "ORDER BY e.sentence LIMIT ?",
                        (key, EXAMPLE_LIMIT + 1),
                    )
                )
        return entry

    def _add_meanings(self, key: int, entry: _Entry, language: str | None) -> None:
        glosses = self._glosses(key, entry, language)
        for row in self.connection.execute(
            "SELECT e.text, e.xml_lang FROM headword_definitions e "
            f"WHERE e.headword = ? AND (? IS NULL OR e.xml_lang = ?){self.scoped} "
            "ORDER BY e.sense, e.scope, e.xml_lang",
            (key, language, language),
        ):
            entry.meanings[row["text"], row["xml_lang"]] = None
        glosses = [gloss for gloss in glosses if gloss not in entry.meanings]
        meanings = list(entry.meanings)
        meanings[_GLOSS_POSITION:_GLOSS_POSITION] = glosses[:_GLOSS_COUNT]
        entry.meanings = dict.fromkeys([*meanings, *glosses[_GLOSS_COUNT:]])

    def _glosses(self, key: int, entry: _Entry, language: str | None) -> list[tuple[str, str]]:
        """Put matching translations first and return the other W and M glosses in order."""
        reverse = self.match.direction == "translation"
        texts: dict[tuple[str, str], str] = {}
        frequency: Counter[tuple[str, str]] = Counter()
        matched: list[sqlite3.Row] = []
        for row in self.connection.execute(
            f"SELECT e.*, {holds_needle('e.value')} AS hit FROM headword_glosses e "
            f"WHERE e.headword = ? AND (? IS NULL OR e.xml_lang = ?){self.scoped}",
            (self.match.needle, key, language, language),
        ):
            gloss = (row["value"], row["xml_lang"])
            texts.setdefault(gloss, row["text"])
            if row["glosses"]:
                frequency[gloss] += row["glosses"]
            if reverse and row["hit"]:
                matched.append(row)
        if matched:
            matched.sort(key=lambda row: row["sentence"])
            entry.counts["occurrences"] = sum(row["occurrences"] for row in matched)
            for row in matched:
                value = (row["value"], row["xml_lang"])
                entry.meanings[texts[value], row["xml_lang"]] = None
                frequency.pop(value, None)
            found = {row[name] for row in matched for name in ("sentence", "next_sentence")}
            entry.sentences = dict.fromkeys(sorted(found - {None}))
        ordered = sorted(frequency, key=lambda gloss: (-frequency[gloss], gloss[1], gloss[0]))
        return [(texts[gloss], gloss[1]) for gloss in ordered]

    def _summarize(self, entry: _Entry, examples: Mapping[int, dict[str, Any]]) -> dict[str, Any]:
        shown = [examples[key] for key in entry.examples]
        # Without any meaning, show the translations of the first sentences with the word.
        sentences = {
            (item["text"], item["xml_lang"]): None
            for example in shown
            for item in example["translations"]
        }
        preferred = {meaning: None for meaning in sentences if meaning[1] == self.language}
        meanings = entry.meanings or preferred or sentences
        truncated = len(entry.sentences) > EXAMPLE_LIMIT or any(
            example["summary_truncated"] for example in shown
        )

        def bounded(values: Iterable[str], limit: int) -> list[str]:
            nonlocal truncated
            kept = list(values)
            truncated = truncated or len(kept) > limit
            result = []
            for value in kept[:limit]:
                text, shortened = match_snippet(value, self.match.query, VALUE_MAX_CHARS)
                truncated = truncated or shortened
                result.append(text)
            return result

        texts = bounded((text for text, _ in meanings), MEANING_LIMIT)
        languages = [xml_lang for _, xml_lang in meanings]
        return {
            "meanings": [
                {"text": text, "xml_lang": xml_lang}
                for text, xml_lang in zip(texts, languages, strict=False)
            ],
            "pronunciations": bounded(entry.pronunciations, PRONUNCIATION_LIMIT),
            "variants": bounded(entry.variants, VARIANT_LIMIT),
            "corpus_ids": entry.corpus_ids,
            "examples": shown,
            "summary_truncated": truncated,
        }
