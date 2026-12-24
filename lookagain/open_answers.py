"""Does a supplier's acknowledgement confirm its price, or does it still wait for our answer?

Two steps, and in doubt a person looks.

1. Words, by code (`doubt`). Some notes go to the manager at once: one that waits for our yes or for a condition, one
   with a choice between two prices, one in another currency with no dollars, one that is only an offer, one too long to
   be read. This is a net of words, English first, and what it misses the second step has to find.
2. Every other note with a price goes to the model a second time, with another question (`model.read_open`): which words
   take the order, and what is each question and each other amount about, out of a closed list, each with its words
   copied from the note. `left_open` decides on that answer by code: the order is taken, every question and every other
   price that code sees is accounted for, and nothing is about the price, the currency, the quantity, the part, the date,
   the payment or our yes."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from typing import NamedTuple

from .lifecycle import plain, stands_in
from .model import MAX_NOTE_CHARS

QUESTION = "the supplier asks something"
TWO_PRICES = "the supplier names more than one price"
OTHER_CURRENCY = "the supplier names another currency and no dollars"
TOO_LONG = "the supplier's answer is too long to be read"
NOT_TAKEN = "the supplier does not say that it takes the order at a price"
NOT_READ = "no model could read the supplier's answer"

_MARK = re.compile(r"[?\u00bf\u037e\u055e\u061f\u1367\u2047-\u2049\u2cfa\ua60f\ufe56\uff1f]")
# the order waits for us, or for a condition: no question needed, a person looks
_WAITS = re.compile(
    r"\b(?:(?:wait(?:ing)?|await(?:ing)?|pending|need|require) (?:for |on )?(?:your|you|we hear|instructions|a yes)|"
    r"we wait|subject to|(?:not valid|not binding|draft)|(?:if|when|once|until|till|provided|as soon as) (?:that )?"
    r"(?:you (?:confirm|agree|accept|approve|sign|say|want|decide|reply|answer|go ahead)|"
    r"we (?:get|have|receive|hear) (?:from )?(?:your?|a yes))|"
    r"your (?:choice|call|pick|decision|approval|answer|reply|go|go-ahead|say)|up to you|reply (?:yes|ok|with)|"
    r"(?:ok|okay|good|fine|work|agreeable) (?:for|with|to) you|"
    r"(?:not|before|until) (?:yet )?(?:i |we )?(?:book|confirm|enter|accept)(?:ed)?|"
    r"(?:should|shall|may|can) (?:i|we) (?:book|proceed|go|enter)|say the word|sign (?:it|this|and|the)|"
    r"(?:please|pls|kindly) (?:\w+ )?(?:approve|accept|decide|choose|pick|select|sign))\b"
    # the same in the languages suppliers here write in; `\w*` for endings
    r"|\b(?:einverstanden|sobald sie|wenn sie (?:best\u00e4tigen|zusagen|zustimmen)|votre (?:accord|choix)|"
    r"usted(?:es)? decid\w*|siempre que|su (?:respuesta|decisi\u00f3n)|sua (?:escolha|resposta)|tercihini\w*|"
    r"onay\u0131n\u0131z\w*)\b",
    re.I,
)
# asked without a question mark: it can be about anything
_ASKS = re.compile(
    r"\b(?:let (?:me|us) know|(?:please|pls|kindly) (?:\w+ )?(?:confirm|advise|reply|respond|answer|tell|say|state|"
    r"check|send|revise|return|ack\w*)|(?:tell|ask|inform) (?:me|us)|(?:should|shall|may|can) (?:i|we)|want us to|"
    r"get back to (?:me|us)|which (?:one|do you|would you|price|option)|send (?:me|us) (?:a|the|your))\b"
    r"|\b(?:bitte um|bitte best\u00e4tigen|teilen sie|sollen wir|wenn sie|warten auf|"
    r"merci de (?:nous|bien|confirmer)|veuillez|dites[- ]nous|votre confirmation|attend\w* votre|"
    r"d\u00edgan(?:os|me)|av\u00edsen\w*|su confirmaci\u00f3n|attend\w* (?:una |la )?vostra|fateci sapere|aguard\w+|"
    r"sua confirma\u00e7\u00e3o|prosimy o|czekamy na|graag uw|laat (?:ons|het)|bekliyoruz)\b"
    r"|\u0436\u0434[\u0435\u0451]\u043c|\u0441\u043e\u043e\u0431\u0449\u0438\u0442\u0435|"
    r"\u043f\u043e\u0434\u0442\u0432\u0435\u0440\u0434\u0438\u0442\u0435|"
    r"\u8bf7(?:\u544a\u77e5|\u786e\u8ba4|\u9009\u62e9|\u56de\u590d)|\u7b49(?:\u60a8|\u4f60|\u8d35\u53f8)|"
    r"\u304a\u77e5\u3089\u305b|\u3054\u78ba\u8a8d|\u3054\u8fd4\u4fe1|"
    r"\uc54c\ub824|\ud655\uc778 (?:\ubd80\ud0c1|\ubc14\ub78d)",
    re.I,
)
# between two prices: a choice, or a price that hangs on how we pay
_CHOICE = re.compile(
    r"\b(?:or|otherwise|either|if|unless|option\w*|alternativ\w*|choose|choice|prefer\w*|versus|vs|tbd|depends|"
    r"interested|prepa\w+|up ?front|deposit|in advance|down payment|"
    r"oder|sonst|entweder|vorkasse|anzahlung|ou|sinon|soit|d'avance|acompte|si|anticipad\w*|adelantad\w*|"
    r"oppure|altrimenti|anticipat\w*|antecipad\w*|lub|albo|przedp\w*|vooruit\w*|veya|ya da|pe\u015fin|ho\u1eb7c|"
    r"tr\u1ea3 tr\u01b0\u1edbc)\b"
    r"|\u0438\u043b\u0438|\u043f\u0440\u0435\u0434\u043e\u043f\u043b\u0430\u0442|\u9884\u4ed8|\u6216|\u524d\u6255|"
    r"\u307e\u305f\u306f|\uc120\ubd88|\ub610\ub294",
    re.I,
)
# an offer that is no order yet, unless the note also says that the order is taken
_OFFER = re.compile(
    r"\bvalid (?:for )?\d+ days|\bpropos\w+|\b(?:counter-?\s?offer|indicative|tentative|provisional)\b|\bquot(?:e|ation)\b(?! (?:ref|no|number))",
    re.I,
)
# words that say the supplier has taken the order, or why there is a second price. Two prices without any of them: a
# person looks, whatever the language
_TAKEN = re.compile(
    r"confirm|\bconf\b|\back|accept|agreed|book|\bok(?:ay)?\b|entered|\bship|invoic|bill|charg|final|correct|revised|"
    r"best\u00e4tig|gebucht|akzeptiert|conferm|potwierdz|bevestig|onayla|"
    r"\u043f\u043e\u0434\u0442\u0432\u0435\u0440\u0436|\u786e\u8ba4|\u78ba\u8a8d|\ud655\uc778",
    re.I,
)
_AMOUNT = (
    r"\d{1,3}(?:,\d{3}){1,3}(?:\.\d{1,6})?|\d{0,9}[.,]\d{1,6}|\d{1,9}"  # bounded, so a long row of digits stays cheap
)
_MONEY = re.compile(rf"(?:US\s?\$|USD|\$)\s*({_AMOUNT})|(?<![\d.,])({_AMOUNT})\s?(?:US\s?\$|USD\b|\$)", re.I)
_DECIMAL = re.compile(r"(?<![\d.,])\d{0,9}[.,]\d{2,4}(?!\d|[.,]\d)")
_FOREIGN = re.compile(
    r"\b(?:EUR|GBP|CNY|RMB|JPY|CHF|CAD|AUD|INR|KRW|TWD|NTD|SEK|NOK|DKK|PLN|CZK|HUF|TRY|BRL|MXN|VND|THB|IDR|MYR|SGD|HKD|"
    r"ZAR|ILS|AED|SAR|RUB|UAH|RON|BGN|PHP|NZD)\b|[\u20ac\u00a3\u00a5\u20b9\u20a9\u20ab\u20ba\u20bd\u0e3f]"
)
_DOLLARS = re.compile(
    r"USD|\$|dollar|d[o\u00f3]lar|\bbucks?\b|\bcents?\b|\u00a2|\u0434\u043e\u043b\u043b\u0430\u0440|\u7f8e\u5143|"
    r"\u7f8e\u91d1|\u30c9\u30eb|\ub2ec\ub7ec|\u062f\u0648\u0644\u0627\u0631",
    re.I,
)
NEAR = 2.0  # a second amount up to this many times higher or lower can be another price for the same piece


_WHY_TWO = re.compile(
    r"\b(?:was|were|previous\w*|old|expired|earlier|list|catalogue|less|minus|off|discount|remise|rebate|promo\w*|credit|"
    r"net|surcharge|increase\w*|freight|tax|tier\w*|breaks?|bands?|scale|lines?|ln|l\d+|riga|qty|quantity|thereafter|"
    r"per (?:set|pair|met(?:er|re)|m|box|pack|\d+)|pair|sets?|ogni)\b|(?:\bEUR|\bGBP).*[/|]|[/|].*(?:\bEUR|\bGBP)",
    re.I,
)


def _amount(text: str) -> float:
    if re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?", text):
        return float(text.replace(",", ""))
    return float(text.replace(",", "."))


def _dollars(note: str) -> set[float]:
    return {_amount(m[1] or m[2]) for m in _MONEY.finditer(note)} - {0.0}


def prices(note: str) -> list[float]:
    """The amounts in a note that look like a price per piece: beside a dollar sign or USD, or with two to four
    decimals."""
    said = list(_dollars(note))
    said += [_amount(x) for x in _DECIMAL.findall(note) if not re.fullmatch(r"\d{1,3},\d{3}", x)]
    return sorted({x for x in said if x > 0})


def _whole(note: str) -> str:
    return unicodedata.normalize("NFKC", _MARK.sub("?", note))


def _own_words(note: str) -> str:
    """The note without the lines it quotes from an earlier message."""
    return "\n".join(x for x in _whole(note).splitlines() if not x.lstrip().startswith(">"))


def _sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!;])\s+|(?<=[?\u3002])\s*|\n+", text) if s.strip()]


def _others(text: str, price: float | None, qty: int | None = None) -> list[float]:
    """The amounts that could be another price for the same piece. "1.500" beside an order for 1,500 is the quantity."""
    if qty and qty >= 1000:
        text = re.sub(rf"(?<![\d.,]){qty // 1000}[.,]{qty % 1000:03d}(?![\d.,]\d)", " ", text)
    said = prices(text)
    if price:
        return [x for x in said if 1 / NEAR <= x / price <= NEAR and abs(x / price - 1) > 1e-4]
    return said if len(said) > 1 else []


def _a_choice(sentences: list[str], others: list[float]) -> bool:
    """A word of choice in a sentence with one of the other amounts, or in the one before or after it."""
    at = {i for i, s in enumerate(sentences) if any(x in others for x in prices(s))}
    return any(_CHOICE.search(s) for i, s in enumerate(sentences) if {i - 1, i, i + 1} & at)


class Doubt(NamedTuple):
    why: str
    sure: bool  # True: a person looks, and the model is not asked


def doubt(note: str | None, price: float | None, qty: int | None = None) -> Doubt | None:
    """What the words of a note show to code: why it may be no confirmation of `price` yet, or None."""
    if len(note or "") > MAX_NOTE_CHARS:
        return Doubt(TOO_LONG, True)
    text = _own_words(note or "")
    sentences = _sentences(text)
    others = _others(text, price, qty)
    if others and _a_choice(sentences, others):
        return Doubt(TWO_PRICES, True)
    if _FOREIGN.search(text) and not _DOLLARS.search(text):
        return Doubt(OTHER_CURRENCY, True)
    if any(_WAITS.search(s) for s in sentences) or (_OFFER.search(text) and not _TAKEN.search(text)):
        return Doubt(TWO_PRICES if others else QUESTION, True)
    asked = _asked(sentences)
    if others and (asked or _CHOICE.search(text) or not (_TAKEN.search(text) or _WHY_TWO.search(text))):
        return Doubt(TWO_PRICES, False)
    return Doubt(QUESTION, False) if asked else None


def _asked(sentences: list[str]) -> list[str]:
    return [s for s in sentences if "?" in s or _ASKS.search(s)]


# What a question can be about. The first ones are the manager's to answer.
OURS = ("price", "currency", "quantity", "part", "date", "payment", "order", "condition", "unclear")
HARMLESS = ("place", "papers", "contact", "other")
# What an amount beside the price of this order can be.
STILL_OPEN, SETTLED = ("choice", "unclear"), ("same", "earlier", "quantity", "elsewhere")
# A question with one of these goes to the manager, whatever the model says that it is about.
_NOT_HARMLESS = re.compile(
    r"\b(?:prices?|pricing|cost|discount|surcharge|prepay\w*|payment|terms|cheaper|quantity|qty|approve|agree|accept|"
    r"proceed|go ahead|acceptable|agreeable|weeks?|deliver(?:y)? date|ship(?:ping)? date|sooner|postpone|delay|instead|"
    r"in place of|substitut\w*|replac\w*|revision|still (?:need|want))\b|\b(?:ok|okay|alright|fine|agreed|deal)\s*\?",
    re.I,
)


def left_open(note: str, answer: Mapping, price: float | None, qty: int | None = None) -> str | None:
    """Why the note is still open after the model's answer (checked against the note by `model_checks.open_check`), or
    None: the order is taken, no question or other amount is ours to decide, and those that code sees in the note are
    all accounted for."""
    text = _own_words(note)
    asks = [(a["about"], a["words"]) for a in answer.get("asks") or []]
    other = [(p["is"], prices(_own_words(p["words"]))) for p in answer.get("prices") or []]
    told = [x for _, found in other for x in found]
    if any(kind not in SETTLED for kind, _ in other) or any(x not in told for x in _to_explain(note, price, qty)):
        return TWO_PRICES
    quoted = [x for x in _whole(note).splitlines() if x.lstrip().startswith(">") and "?" in x]
    if any(
        _others(f"{x} {price}", price, qty) for x in quoted
    ):  # a quoted line can hide a question about another price
        return TWO_PRICES
    if any(about not in HARMLESS or prices(words) for about, words in asks):
        return QUESTION
    for s in _asked(_sentences(text)):
        if _NOT_HARMLESS.search(s) or not any(_overlap(words, s) for _, words in asks):
            return QUESTION
    return None if stands_in(answer.get("accepted"), text) else NOT_TAKEN


def _to_explain(note: str, price: float | None, qty: int | None) -> list[float]:
    """The other prices the model has to say something about. Without a doubt in words only amounts in dollars count, so
    that a size or a date is not one, and only beside a second one: a single amount is the price itself."""
    others, found = _others(_whole(note), price, qty), doubt(note, price, qty)
    if found and found.why == TWO_PRICES:
        return others
    dollars = _dollars(_whole(note))
    return [x for x in others if x in dollars] if len(dollars) > 1 else []


def _overlap(words: str, sentence: str) -> bool:
    """The quoted words stand in this sentence, or it stands in them."""
    return bool(stands_in(words, sentence)) or plain(sentence).casefold() in plain(words).casefold()
