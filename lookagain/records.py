"""The shapes of the records a run passes around: offers, receipts, orders, questions, decisions.

They cross Dapr, Relate and the trace as JSON, so they stay plain dicts at run time; these types
say which fields each one has and which values a status, an order kind or a supplier can take.
"""

from __future__ import annotations

from typing import Literal, NewType, NotRequired, TypedDict

SupplierId = Literal["dk", "alt"]
SUPPLIER_NAMES: dict[str, str] = {"dk": "the primary supplier", "alt": "the second approved supplier"}

Mode = Literal["scratch", "plain", "reapprove", "look_again"]
LineClass = Literal["changed", "within_ppv", "price_down", "unchanged", "refused"]
ChangeKind = Literal["offer.eol", "offer.status", "offer.short", "offer.terms", "offer.price_up"]
OrderKind = Literal[
    "order.place",
    "order.place.price_rise",
    "order.resend",
    "order.again",
    "order.outside",
    "order.unauthorized",
    "order.expedite",
]
# Three names that are only text or a number at run time, kept apart so one is not given for another.
RunId = NewType("RunId", str)
InstanceId = NewType("InstanceId", str)  # of the workflow, or of a child workflow of it
LineNo = NewType("LineNo", int)  # a line of the parts list

# How an order line ended.
How = Literal[
    "sent",
    "sent_after_lookup",
    "resent_after_timeout",
    "already_recorded",
    "found_by_lookup",
    "confirmed_by_person",
    "pending",
    "unknown",
    "unknown_expired",
    "refused",
    "reask",
    "expired",
]
RecordStatus = Literal["sent", "processing", "accepted", "open", "confirmed_by_person"]


class Offer(TypedDict):
    """A supplier's offer for one part, as read."""

    line: NotRequired[int]
    dist: SupplierId
    mpn: NotRequired[str]
    unit_price: float
    stock: int
    lead_weeks: float
    packaging: str
    moq: int
    status: NotRequired[str]
    life: NotRequired[dict]  # what the status says, read by code or the model (lifecycle.py)
    fingerprint: NotRequired[str]
    seq: NotRequired[int]
    boot: NotRequired[str]
    description: NotRequired[str]


class Limit(TypedDict):
    """What one approval allows at one supplier."""

    dist: str
    qty: int
    max_price: float


class OrderChoice(TypedDict):
    """One order inside an option the manager can pick."""

    dist: str
    qty: int
    unit_price: float


class Option(TypedDict):
    """One answer on a card. Code writes it; the model never changes it."""

    id: str
    text: str
    orders: list[OrderChoice]
    extra_usd: float
    on_time: NotRequired[bool]
    backorder_ok: NotRequired[bool]
    fee_per_unit: NotRequired[float]
    start_week: NotRequired[int]


class Receipt(TypedDict):
    """What was approved for one line, by whom, and until when."""

    line: NotRequired[int]
    unit_price: float
    qty: int  # the pieces to order: the need, or the supplier's minimum order when that is more
    need: NotRequired[int]  # the pieces the line needs; without it, the same as qty
    dist: NotRequired[str]  # the supplier approved; without it, the primary one
    ppv: float
    fingerprint: NotRequired[str]
    packaging: NotRequired[str]
    moq: NotRequired[int]
    package: NotRequired[str]
    decision: NotRequired[str | None]
    decision_orders: NotRequired[list[OrderChoice]]
    decision_dists: NotRequired[list[str]]
    backorder_ok: NotRequired[bool]
    approved_total: NotRequired[float | None]
    limits: NotRequired[str | list[Limit] | None]  # JSON text in Relate
    expires: NotRequired[float | None]
    approvers: NotRequired[list[str] | None]
    authority: NotRequired[str | None]
    extra_usd: NotRequired[float | None]
    po_total: NotRequired[float | None]
    version: NotRequired[int]


class OrderRecord(TypedDict):
    """The run's own record of one order (Relate)."""

    status: RecordStatus
    order_id: int | None
    customer_ref: str
    qty: int
    unit_price: NotRequired[float]


class Decision(TypedDict):
    """Rulegate's answer about one action."""

    decision: str
    kind: str
    target: str
    rules: list[str]
    first: list[str]
    why: list[str]
    rule_text: list[str]
    guides: list[str]


class Budget(TypedDict):
    approved: float
    spent: float


class DeliveryRecord(TypedDict):
    """A supplier's deliveries so far, across POs."""

    deliveries: int
    on_time: int
    late_weeks: float
    from_look_again: int
    source: str | None
    on_time_pct: NotRequired[float | None]
