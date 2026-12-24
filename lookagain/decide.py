"""The rule that decides, for one approved line, whether it can be ordered now: the workflow
uses it before every order, and the replay check runs the same code on the recorded inputs."""

from __future__ import annotations

from . import rules
from .records import LineClass, Offer, Receipt


def classify(rc: Receipt, off: Offer, qty: int) -> LineClass:
    """changed: ask the manager (rules.facts says what counts as a change); within_ppv: order and
    tell the manager; price_down or unchanged: order."""
    if rules.facts(rc, off, qty):
        return "changed"
    if off["unit_price"] > rc["unit_price"] + rules.PRICE_EPS:
        return "within_ppv"
    if off["unit_price"] < rc["unit_price"] - rules.PRICE_EPS:
        return "price_down"
    return "unchanged"
