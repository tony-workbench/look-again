"""The checks a model's answer must pass before it is used. Each returns None when the answer is
good, else a Refusal: a fixed code for the trace, and a few words for the model's second try."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable, Mapping, Sequence
from typing import NamedTuple, cast

from . import prompts
from .lifecycle import VALUES, fault, stands_in
from .text_numbers import data_numbers, evaluate, invented, numbers, written_numbers

MAX_NOTE_NUMBERS = 24  # a note with more numbers than this is checked in one step, not two (it takes too long)
MAX_QUOTES, LONGEST_QUOTE = 6, 60  # of words that mean a number; a longer one is a sentence


class Refusal(NamedTuple):
    code: str  # not_json, cut_off, wrong_shape, wrong_lines, ... (see docs/how-it-works.md)
    why: str  # what the model is told
    prompt: str | None = None  # a shorter prompt for the next try, when only a part is asked again


Check = Callable[[dict], Refusal | None]


def _is_text(v: object) -> bool:
    """Text that can be stored: JSON also lets half a character through, which no database takes."""
    if not isinstance(v, str):
        return False
    try:
        v.encode()
    except UnicodeEncodeError:
        return False
    return True


def _is_line(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)  # True would pass as line 1


def _is_price(v: object) -> bool:
    """A finite number from 0 up. JSON as Python reads it also has NaN, Infinity and numbers of any length."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return False
    try:
        return math.isfinite(float(v)) and v >= 0
    except OverflowError:
        return False


def _data_numbers_in(*records: object) -> list[float]:
    return [abs(x) for x in numbers(json.dumps(records, default=str))]


def match_numbers(line: Mapping) -> list[float]:
    """The numbers a line's reason may give: those in our parts-list line, the offers' structured
    values (data_numbers), how many more or fewer an offer has in stock than the line needs, and
    what the line costs at each offer's price."""
    vals = _data_numbers_in({k: v for k, v in line.items() if k != "offers"})
    for o in line.get("offers") or []:
        vals += data_numbers(o)
        st, pr, q = o.get("stock") or 0, o.get("unit_price") or 0, line.get("qty") or 0
        vals += [abs(st - q), pr * q]
    return vals


class MatchAnswer:
    """The matcher's answers for one batch. A line that passes on its own is kept at once, so a second
    try asks only for the lines still missing."""

    def __init__(self, lines: Sequence[Mapping], weeks: float, prompt_for: Callable[[list], str]) -> None:
        self.lines = {x["line"]: x for x in lines}
        self.known = {n: [*match_numbers(x), float(weeks)] for n, x in self.lines.items()}
        self.prompt_for = prompt_for
        self.kept: dict[int, dict] = {}

    def _line_refusal(self, a: dict) -> Refusal | None:
        n = a["line"]
        if not _is_text(a.get("dist")) or not (a.get("why") is None or _is_text(a["why"])):
            return Refusal("wrong_shape", f'"dist" and "why" of line {n} must be text')
        dists = {o.get("dist") for o in self.lines[n].get("offers") or []} or {"dk"}
        if a.get("dist") not in dists:
            return Refusal("unknown_supplier", f"line {n} names a supplier that is not among its offers")
        made_up = invented(a.get("why") or "", self.known[n])
        if made_up:
            return Refusal("invented_number", f"the reason for line {n} has {made_up[0]:g}, which is not in the data")
        return None

    def check(self, answer: dict) -> Refusal | None:
        rows = answer.get("lines")
        if not isinstance(rows, list):
            return Refusal("wrong_shape", 'it has no list "lines"')
        rows = [a for a in rows if isinstance(a, dict)]
        said = [a.get("line") for a in rows]
        todo = self.lines.keys() - self.kept.keys()
        first: Refusal | None = None
        for a in rows:
            n = a.get("line")
            if not _is_line(n) or n not in todo:
                bad: Refusal | None = Refusal("wrong_lines", "it has a line that was not asked for")
            elif said.count(n) > 1:
                bad = Refusal("duplicate_line", f"line {n} is there twice")
            else:
                bad = self._line_refusal(a)
            if bad is None:
                self.kept[a["line"]] = a
            first = first or bad
        missing = [x for n, x in self.lines.items() if n not in self.kept]
        if not missing:
            return None
        first = first or Refusal("wrong_lines", f"line {missing[0]['line']} is missing")
        return first._replace(prompt=self.prompt_for(missing))


def card_numbers(
    line: Mapping, receipt: Mapping, offer: Mapping, options: Sequence[Mapping], history: Mapping | None = None
) -> list[float]:
    """The numbers a manager's card may show: those in our line, the approval, code's options and the
    line's recorded history; the supplier's offer as structured data (data_numbers); and the few a
    person reads straight off them (how many short, the price change, the variance as a percent,
    the approved ceiling, the line total)."""
    vals = _data_numbers_in(line, receipt, options, history)
    vals += data_numbers(offer)
    ap, now = receipt.get("unit_price") or 0, offer.get("unit_price") or 0
    qty, ppv = receipt.get("qty") or line.get("qty") or 0, receipt.get("ppv") or 0
    vals += [abs(qty - (offer.get("stock") or 0)), abs(now - ap), ppv * 100, ap * (1 + ppv), qty * ap, qty * now]
    if receipt.get("need"):
        vals.append(abs(receipt["need"] - (offer.get("stock") or 0)))
    if ap:
        vals.append(abs(now / ap - 1) * 100)
    return vals


def late_numbers(line: Mapping, delivery: Mapping, options: Sequence[Mapping]) -> list[float]:
    return _data_numbers_in(line, delivery, options)


def card_check(options: Sequence[Mapping], known: list[float]) -> Check:
    """A card needs a title, exactly the options code gave, and no number that is not in the data."""
    ids = [o["id"] for o in options]

    def check(a: dict) -> Refusal | None:
        if not _is_text(a.get("title")):
            return Refusal("wrong_shape", "it has no title")
        if not (a.get("note") is None or _is_text(a["note"])):
            return Refusal("wrong_shape", "its note must be text")
        given = a.get("options")
        if not isinstance(given, list) or [o.get("id") if isinstance(o, dict) else None for o in given] != ids:
            return Refusal("wrong_options", "its options are not the ones given")
        made_up = invented(f"{a['title']} {a.get('note') or ''}", known)
        return Refusal("invented_number", f"it has {made_up[0]:g}, which is not in the data") if made_up else None

    return check


def _is_quote(words: str, note: str) -> bool:
    """A few whole words of the note, with a letter among them."""
    return len(words) <= LONGEST_QUOTE and bool(re.search(r"[^\W\d_]", words)) and stands_in(words, note) is not None


def price_check(note: str, qty: int | None) -> Check:
    """The price must be made from the note's own numbers, never one the model made up: a number
    written there (in any way a person would read it); or the model's own working, an expression whose
    every number is written in the note, that comes to the price; or worked out from them (and the
    order's quantity) in at most two plain steps, such as a pack price divided by the pack size, a line
    total less freight divided by the pieces, a surcharge added, a credit spread over the line, or a
    percentage off or on. A number the note has as a word only (a dozen, in any language) counts in the working when
    the answer quotes the word and the quote stands in the note: code need not know the word, but where it does, it
    must agree."""
    written = written_numbers(note)
    per = written | {100.0, 1000.0} | ({float(qty)} if qty else set())  # what a price may be divided by

    def step(xs: set[float]) -> set[float]:
        out: set[float] = set()
        for x in xs:
            out.update(x / d for d in per if d and d != x)
            for y in written:
                out.update((x - y, y - x))
                if x in written and x != y:  # a surcharge: two written numbers
                    out.add(x + y)
                if 0 < y < 100:
                    out.update((x * (1 - y / 100), x * (1 + y / 100)))
        return out

    def quoted(rows: object) -> set[float]:
        """The numbers the model read from words it copied out of the note."""
        out: set[float] = set()
        for q in rows[:MAX_QUOTES] if isinstance(rows, list) else []:
            words, n = (q.get("words"), q.get("number")) if isinstance(q, dict) else (None, None)
            if not isinstance(words, str) or not _is_price(n) or not _is_quote(words, note):
                continue
            known = written_numbers(words)
            if n in known or not (known or re.search(r"\d", words)):
                out.add(float(cast(float, n)))
        return out

    def made_from_the_note(v: float, work: object, more: set[float]) -> bool:
        def near(w: float | None) -> bool:
            return w is not None and abs(v - w) <= max(1e-9, 1e-4 * abs(v))

        if isinstance(work, str) and near(evaluate(work, per | more)):
            return True
        one = written | step(written)
        return any(map(near, one)) or (len(written) <= MAX_NOTE_NUMBERS and any(map(near, step(one))))

    def check(a: dict) -> Refusal | None:
        v = a.get("unit_price")
        if v is None:
            return None
        if not _is_price(v):
            return Refusal("wrong_shape", "unit_price must be a number or null")
        if made_from_the_note(v, a.get("work"), quoted(a.get("quotes"))):
            return None
        return Refusal(
            "price_not_in_note", f"{v:g} cannot be worked out from the numbers in the note and the words quoted from it"
        )

    return check


MOST_POINTS = 20  # questions or amounts one note is taken to hold


def open_check(note: str) -> Check:
    """Subjects and kinds out of the closed lists, each with words copied from the note (open_answers.py)."""
    lists = {
        "asks": ("about", prompts.JOBS["read_open"].schema["properties"]["asks"]),
        "prices": ("is", prompts.JOBS["read_open"].schema["properties"]["prices"]),
    }

    def check(a: dict) -> Refusal | None:
        if a.get("accepted") is not None and not stands_in(a["accepted"], note):
            return Refusal("not_in_the_text", '"accepted" must be copied exactly from the note, or null')
        for name, (key, schema) in lists.items():
            rows, known = a.get(name), schema["items"]["properties"][key]["enum"]
            if not isinstance(rows, list) or len(rows) > MOST_POINTS or not all(isinstance(r, dict) for r in rows):
                return Refusal("wrong_shape", f'"{name}" must be a list of at most {MOST_POINTS}')
            for r in rows:
                if r.get(key) not in known:
                    return Refusal("wrong_shape", f'"{key}" must be one of {", ".join(known)}')
                if not stands_in(r.get("words"), note):
                    return Refusal("not_in_the_text", f'"words" in "{name}" must be copied exactly from the note')
        return None

    return check


def status_check(text: str) -> Check:
    """One of the five values, with the words that say so copied from the supplier's text (lifecycle.py)."""

    def check(a: dict) -> Refusal | None:
        bad = fault(a, text)
        return Refusal("not_in_the_text" if a.get("status") in VALUES else "wrong_shape", bad) if bad else None

    return check
