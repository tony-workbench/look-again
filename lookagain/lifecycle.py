"""What a supplier's status says about a part's life, as data: one value of five, and a last order date.

  active                 made and sold as usual: nothing to ask
  not_for_new_designs    it may be ordered, and every card for the line shows it
  last_time_buy          it ends, and orders are still taken for a last time ┐ an approval does not cover it
  discontinued           it has ended, or is being ended                     ┘ (policy/purchasing.md rule 2)
  unknown                the manager is asked, never a silent order

A plain code from the supplier ("Active", "EOL") is read here. Any other text is read by the model in one small call
(model.read_status), checked by `checked`, and kept beside the offer as `life` (activities_status.py). Only `shown`
reaches a card or another model call: words written here and a checked date, never the supplier's own text.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from typing import Literal, NamedTuple, cast, get_args

from . import dates

Value = Literal["active", "not_for_new_designs", "last_time_buy", "discontinued", "unknown"]
Kind = Literal["normal", "nrnd", "ended", "unknown"]  # what follows from it

VALUES: tuple[Value, ...] = get_args(Value)
KINDS: dict[Value, Kind] = {
    "active": "normal",
    "not_for_new_designs": "nrnd",
    "last_time_buy": "ended",
    "discontinued": "ended",
    "unknown": "unknown",
}
SHOWN: dict[Value, str] = {
    "active": "active",
    "not_for_new_designs": "not recommended for new designs",
    "last_time_buy": "last-time buy",
    "discontinued": "discontinued",
    "unknown": "not clear",
}
NO_DATE = "last order date to be confirmed"
LONGEST = 600  # characters; a longer field is no status, and is not read
# Plain codes, whole and alone: "In_Production", "last-time buy"
_CODES: dict[str, Value] = {
    "active": "active",
    "in production": "active",
    "full production": "active",
    "in full production": "active",
    "mass production": "active",
    "in mass production": "active",
    "nrnd": "not_for_new_designs",
    "not for new designs": "not_for_new_designs",
    "not recommended for new designs": "not_for_new_designs",
    "ltb": "last_time_buy",
    "last time buy": "last_time_buy",
    "eol": "discontinued",
    "end of life": "discontinued",
    "obsolete": "discontinued",
    "discontinued": "discontinued",
}
_HIDDEN = re.compile(r"[\u200b-\u200f\u2060\ufeff\u202a-\u202e\u2066-\u2069]")


class Status(NamedTuple):
    value: Value
    last_order: str | None = None  # "2027-06-30", "2027-06", "2027-Q2", "2027-W24", "2027", or digits as written

    @property
    def kind(self) -> Kind:
        return KINDS[self.value]

    @property
    def shown(self) -> str:
        """Words for a card. A last-time buy without a confirmed date says so: the manager has to ask for it."""
        if self.value != "last_time_buy":
            return SHOWN[self.value]
        return f"{SHOWN[self.value]}, " + (f"last orders {self.last_order}" if self.last_order else NO_DATE)


UNKNOWN = Status("unknown")


def plain(text: str | None) -> str:
    """The field as it is read: one form of each letter and digit, no hidden marks, single spaces."""
    said = _HIDDEN.sub("", unicodedata.normalize("NFKC", text or ""))
    return " ".join("".join(str(unicodedata.decimal(c)) if c.isdecimal() else c for c in said).split())


def coded(text: str | None) -> Status | None:
    """What a field says that needs no model: a plain code, nothing at all, or far too much. Else None."""
    said = plain(text)
    if not said or len(said) > LONGEST:
        return UNKNOWN
    value = _CODES.get(re.sub(r"[\s_-]+", " ", said).strip(" .").lower())
    return Status(value) if value else None


# Scripts that join words to what follows, or write no spaces at all
_JOINED = re.compile(r"[\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u3400-\u9fff\uac00-\ud7a3]")


def stands_in(words: object, text: str) -> str | None:
    """Words copied out of a text, or None when they do not stand in it as whole words and numbers. Capitals and
    spaces do not matter."""
    said, whole = plain(words).casefold() if isinstance(words, str) else "", plain(text).casefold()
    if not said:
        return None
    letter = r"[^\W\d_]"
    before, after = (
        r"\d" if c.isdigit() else letter if c.isalpha() and not _JOINED.match(c) else "(?!)"
        for c in (said[0], said[-1])
    )
    found = re.search(rf"(?<!{before}){re.escape(said)}(?!{after})", whole)
    return said if found else None


def fault(answer: Mapping, text: str) -> str | None:
    """What is wrong with the model's reading, or None: one of the five values, and words that stand in the text."""
    if answer.get("status") not in VALUES:
        return f'"status" must be one of {", ".join(VALUES)}'
    said = stands_in(answer.get("words"), text) or ""
    if answer["status"] != "unknown" and not (_JOINED.search(said) or re.search(r"(?:[^\W\d_].*){2}", said)):
        return '"words" must be copied exactly from the text'
    return None


def checked(answer: Mapping, text: str) -> Status:
    """The reading as data. A date the text does not plainly write is left out."""
    value = cast(Value, answer["status"])
    said = answer.get("last_order")
    quote = stands_in(answer.get("date_words"), text)
    when = dates.confirmed(plain(said) if isinstance(said, str) else None, quote, plain(text).casefold())
    return Status(value, when if value == "last_time_buy" else None)


def kept(life: object) -> Status | None:
    """A reading as stored beside an offer, or None when it is none."""
    if not isinstance(life, Mapping) or life.get("value") not in VALUES:
        return None
    return Status(life["value"], life.get("last_order"))


def of(offer: object) -> Status | None:
    """The status of an offer: the reading kept with it, else its plain code, else unknown. None when the record has
    no status: an offer noted before the field was kept, or a price confirmed in a note."""
    if not isinstance(offer, Mapping):
        return None
    if found := kept(offer.get("life")):
        return found
    said = offer.get("status")
    return None if said is None else coded(said) or UNKNOWN


def moved(before: Mapping, now: Mapping) -> bool:
    """Whether the status needs a new answer: it ends or is unknown now, and the one asked about said something else."""
    was, life = of(before), of(now)
    if life is None or life.kind in ("normal", "nrnd"):
        return False
    if life.kind == "unknown":
        return plain(before.get("status")).lower() != plain(now.get("status")).lower()
    return was != life
