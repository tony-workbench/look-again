"""A last order date in a supplier's text: what we write, and whether the text really says it.

Kept as 2028-06-30, 2028-06, 2028-Q2, 2028-W24 or 2028, or as the supplier wrote it when its digits can be read two
ways. A date that cannot be confirmed is no date: a wrong day on the manager's card is worse than none.

months.json has the names of the months in some fifty languages (Unicode CLDR), each with the months it can mean.
"""

from __future__ import annotations

import json
import re
import unicodedata
from datetime import date
from pathlib import Path
from typing import NamedTuple

LONGEST = 60  # characters of a quoted date; anything longer is a sentence
_ISO = re.compile(r"(20\d\d)(?:-(?:(\d\d)(?:-(\d\d))?|Q([1-4])|W(\d\d)))?", re.ASCII)
_TWO = re.compile(r"(\d{1,2})[./-](?:(\d{1,2})[./-])?((?:20)?\d\d)", re.ASCII)
_QUARTER = re.compile(
    r"(?<![^\W\d_])q\s?[1-4]|[1-4]\s?q(?![^\W\d_])|quart|kwart|trim|tertial|кварт|\d\s?\u5b63|\u5b63\u5ea6|\u56db\u534a\u671f|\ubd84\uae30"
)
_WEEK = re.compile(
    r"(?<![^\W\d_])(?:k\.?w|c\.?w|w|wk|wks|week|uge|uke|hét|hafta)(?![^\W\d_])|woche|vecka|semai?n|settiman|týd|tydz|tyžd|нед|тиж|\d\s?[\u5468\u9031\uc8fc]|\u7b2c\s?\d+\s?[\u5468\u9031]"
)
_BETWEEN = r"\s*(?:[./\u2013\u2014-]|[\u5e74\u6708\u65e5\ub144\uc6d4\uc77c]|tháng|năm)\s*"
_NUMERIC = re.compile(rf"(\d{{1,4}}){_BETWEEN}(\d{{1,4}})(?:{_BETWEEN}(\d{{1,4}}))?")
_WORD = re.compile(r"[^\W\d_](?:[^\W\d_]|\p)*".replace(r"\p", "[\u0300-\u036f\u0900-\u0dff\u0e00-\u0eff\u1000-\u109f]"))


class Day(NamedTuple):
    """A date as far as it is given."""

    year: int
    month: int | None = None
    day: int | None = None
    quarter: int | None = None
    week: int | None = None


def _bare(word: str) -> str:
    """A word without its accents, for suppliers who leave them out."""
    return "".join(c for c in unicodedata.normalize("NFD", word) if not "\u0300" <= c <= "\u036f")


MONTHS: dict[str, set[int]] = {}
for _name, _months in json.loads((Path(__file__).parent / "months.json").read_text()).items():
    for _spelt in {_name, _bare(_name)}:
        MONTHS.setdefault(_spelt, set()).update(_months)
_LONG = [(name, months) for name, months in MONTHS.items() if len(name) > 3]


def _month_of(word: str) -> set[int]:
    """The months a word can mean: a month's name, or the first letters of one (three or more)."""
    if found := MONTHS.get(word) or MONTHS.get(_bare(word)):
        return found
    if len(word) < 3:
        return set()
    return set().union(*(months for name, months in _LONG if name.startswith(word)))


def two_ways(said: str) -> bool:
    """A date in digits that can be read two ways: 03/04/2028 (day or month first), 06/28 (a day or a year)."""
    m = _TWO.fullmatch(said)
    if m is None or not 1 <= int(m[1]) <= 12:
        return False
    return len(m[3]) == 2 if m[2] is None else m[1] != m[2] and 1 <= int(m[2]) <= 12


def _parsed(said: str) -> Day | None:
    m = _ISO.fullmatch(said)
    if m is None:
        return None
    got = Day(int(m[1]), *(int(x) if x else None for x in m.groups()[1:]))
    try:
        date(got.year, got.month or 1, got.day or 1)
        date.fromisocalendar(got.year, got.week or 1, 1)
    except ValueError:
        return None
    return got


def is_date(said: str) -> bool:
    """Whether a last order date is written as we keep it."""
    return _parsed(said) is not None or two_ways(said)


def _is_year(digits: str, year: int, *, last: bool) -> bool:
    """2028, or 28 when nothing comes after it: 23/04/28 is no day in 2023."""
    return digits == str(year) or (last and digits == str(year % 100).zfill(2))


def _in_digits(quote: str, d: Day) -> bool:
    """2028-06-30, 30.6.2028, 20280630, 06/2028. The year is first or last, and a day and month that could change
    places are not confirmed."""
    core = re.sub(r"^\D+|\D+$", "", quote)
    if m := re.fullmatch(r"(20\d\d)(\d\d)(\d\d)?", core):
        return (int(m[1]), int(m[2]), int(m[3]) if m[3] else None) == (d.year, d.month, d.day)
    m = _NUMERIC.fullmatch(core)
    if m is None:
        return False
    a, b, c = m.groups()
    if len(a) == 4:
        return (int(a), int(b), int(c) if c else None) == (d.year, d.month, d.day)
    if c is None:
        return d.day is None and b == str(d.year) and int(a) == d.month
    if a != b and int(a) <= 12 and int(b) <= 12:
        return False
    return _is_year(c, d.year, last=True) and sorted((int(a), int(b))) == sorted((d.day or 0, d.month or 0))


def _in_words(quote: str, d: Day) -> bool:
    """30 June 2028, juin 2028, June 30th, 2028: the month's name, the year and the day, and no other number."""
    named = [m for word in _WORD.findall(quote) if (m := _month_of(word))]
    if not named or any(d.month not in m for m in named):
        return False
    numbers = re.findall(r"\d+", quote)
    if d.day is None:
        return len(numbers) == 1 and _is_year(numbers[0], d.year, last=re.search(r"['\u2019]\s?\d", quote) is not None)
    if len(numbers) != 2:
        return False
    first, last = numbers
    return (int(first) == d.day and _is_year(last, d.year, last=True)) or (first == str(d.year) and int(last) == d.day)


def _in_part(quote: str, d: Day) -> bool:
    """Q3 2028, 2028-W24, KW 24/28: the word for it, its number and the year."""
    number = d.quarter or d.week
    said = re.findall(r"\d+", quote)
    if len(said) != 2 or not (_QUARTER if d.quarter else _WEEK).search(quote):
        return False
    first, last = said
    return (int(first) == number and _is_year(last, d.year, last=True)) or (
        first == str(d.year) and int(last) == number
    )


_LATIN = r"a-z\u00c0-\u024f\u0370-\u05ff"  # letters of scripts that put spaces between words
_OTHER_NUMBER = re.compile(r"(?<![^\W\d_])(?:v|ver|vers|version|rev|h|hy|pcn|pdn|ref|no|nr|art|p/?n)[\s.:#-]*$")


def _whole(quote: str, text: str) -> bool:
    """Whether the quote is all of the date where it stands: not the end of CW06/28, KW 06/28, H1/28 or ver 3.4.28."""
    places = [m.start() for m in re.finditer(re.escape(quote), text)]
    return any(_free(quote, text[max(0, at - 16) : at], text[at + len(quote) :]) for at in places)


def _free(quote: str, before: str, after: str) -> bool:
    if quote[0].isdigit():
        if re.search(rf"[{_LATIN}\d./-]$", before) or _OTHER_NUMBER.search(before):
            return False
        near = "".join(before.split()[-1:])  # the word just before
        if _WEEK.search(near) or _QUARTER.search(near + quote[0]):
            return False
    return not (quote[-1].isdigit() and re.match(rf"[{_LATIN}\d]|[./-]\d", after))


def confirmed(said: object, quote: str | None, text: str) -> str | None:
    """The date `said` when the words quoted from the text write it, and nothing else; else None. The quote and the
    text are in small letters (lifecycle.stands_in)."""
    if not quote or not isinstance(said, str) or len(quote) > LONGEST:
        return None
    quote = quote.strip(" .,;:()")
    if not quote or not _whole(quote, text):
        return None
    if two_ways(quote):
        return quote  # nobody can say which it is, so it is shown as it stands
    d = _parsed(said)
    if d is None:
        return None
    if d.quarter or d.week:
        return said if _in_part(quote, d) else None
    if _QUARTER.search(quote) or _WEEK.search(quote):
        return None
    if d.month is None:
        return (
            said
            if re.findall(r"\d+", quote) == [str(d.year)] and not any(map(_month_of, _WORD.findall(quote)))
            else None
        )
    return said if _in_digits(quote, d) or _in_words(quote, d) else None
