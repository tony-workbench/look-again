"""The options of a changed line's card as code wrote them up to blind-17, before an order had to be for the
supplier's minimum. Answers of those sets do not keep the options in full, and their scores count the numbers
in them as known, so the stored scores need the words of that time. Answers from blind-18 on keep them (`given`).

Nothing in a run uses this file. Do not change it: a stored score would change with it.
"""

from __future__ import annotations

import sys
from collections.abc import Sequence
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lookagain import rules  # noqa: E402
from lookagain.records import SUPPLIER_NAMES, Offer, Option, Receipt  # noqa: E402

ENDED = ("EOL", "LTB")  # the two words a run took for the end of a part then


def supplier_name(dist: str) -> str:
    return SUPPLIER_NAMES.get(dist, dist)


# --- a line that changed after its approval ----------------------------------------------------


def _split(off: Offer, other: Offer, short: int, approved_usd: float) -> Option:
    cost = off["stock"] * off["unit_price"] + short * other["unit_price"]
    return {
        "id": "split",
        "orders": [
            {"dist": off["dist"], "qty": off["stock"], "unit_price": off["unit_price"]},
            {"dist": other["dist"], "qty": short, "unit_price": other["unit_price"]},
        ],
        "extra_usd": round(cost - approved_usd, 2),
        "on_time": True,
        "text": f"Buy {off['stock']} from {supplier_name(off['dist'])} and {short} from "
        f"{supplier_name(other['dist'])} (USD {other['unit_price']}): line total USD {cost:.2f}, "
        f"USD {cost - approved_usd:.2f} over approval.",
    }


def _all_from(option_id: str, off: Offer, qty: int, approved_usd: float, text: str) -> Option:
    return {
        "id": option_id,
        "orders": [{"dist": off["dist"], "qty": qty, "unit_price": off["unit_price"]}],
        "extra_usd": round(qty * off["unit_price"] - approved_usd, 2),
        "on_time": True,
        "text": text,
    }


def _short_options(qty: int, rc: Receipt, off: Offer, others: Sequence[Offer]) -> list[Option]:
    short = qty - off["stock"]
    out = [_split(off, o, short, qty * rc["unit_price"]) for o in others if o["stock"] >= short]
    wait = f"Buy {off['stock']} from {supplier_name(off['dist'])}, the other {short} wait {off['lead_weeks']} weeks."
    late = _all_from("wait", off, qty, qty * rc["unit_price"], wait)
    return [*out, {**late, "on_time": False, "backorder_ok": True}]


def _price_options(qty: int, rc: Receipt, off: Offer, others: Sequence[Offer]) -> list[Option]:
    approved = qty * rc["unit_price"]
    accept = f"Accept the new price USD {off['unit_price']} (was USD {rc['unit_price']})."
    out = [_all_from("accept", off, qty, approved, accept)]
    for o in others:
        if o["stock"] >= qty:
            text = f"Buy all {qty} from {supplier_name(o['dist'])} (USD {o['unit_price']})."
            out.append(_all_from(f"alt_{o['dist']}", o, qty, approved, text))
    return out


def _again_option(qty: int, rc: Receipt, off: Offer, expired: bool) -> Option:
    """Packaging, MOQ or end-of-life changed, or the approval expired."""
    gone = (  # a change read earlier that is gone again now
        off["packaging"] == rc.get("packaging", off["packaging"])
        and off["moq"] == rc.get("moq", off["moq"])
        and off.get("status") not in ENDED
    )
    if expired:
        text = f"Approve again: {qty} at USD {off['unit_price']} (the approval expired before it was ordered)."
    elif gone:
        text = f"Order as approved: {qty} at USD {off['unit_price']} (the change read earlier is gone now)."
    else:
        text = f"Accept: {off['packaging']}, MOQ {off['moq']}, status {off.get('status')}."
    return _all_from("accept", off, max(qty, off["moq"]), qty * rc["unit_price"], text)


def card_options(qty: int, rc: Receipt, off: Offer, alt_offers: Sequence[Offer], expired: bool = False) -> list[Option]:
    """The options on a changed line's card. Code writes them (orders, quantities, prices); the
    model only words the card around them."""
    if qty > off["stock"]:
        options = _short_options(qty, rc, off, alt_offers)
    elif rules.above_variance(off["unit_price"], rc):
        options = _price_options(qty, rc, off, alt_offers)
    else:
        options = [_again_option(qty, rc, off, expired)]
    skip = "Do not buy this line for now (this batch cannot be finished)."
    return [*options, {"id": "skip", "orders": [], "extra_usd": 0, "on_time": False, "text": skip}]
