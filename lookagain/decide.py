"""The rule that decides, for one approved line, whether it can be ordered now: the workflow
uses it before every order, and the replay check runs the same code on the recorded inputs."""
from __future__ import annotations

from . import rules


def classify(rc: dict, off: dict, qty: int) -> str:
    """changed: ask the manager; within_ppv: order and tell the manager; price_down or
    unchanged: order."""
    if off.get("status") in ("EOL", "LTB"):
        return "changed"
    if off["stock"] < qty:
        return "changed"
    if off["packaging"] != rc.get("packaging", off["packaging"]) or off["moq"] != rc.get("moq", off["moq"]):
        return "changed"
    if rules.above_variance(off["unit_price"], rc):
        return "changed"
    if off["unit_price"] > rc["unit_price"] + 1e-12:
        return "within_ppv"
    if off["unit_price"] < rc["unit_price"] - 1e-12:
        return "price_down"
    return "unchanged"
