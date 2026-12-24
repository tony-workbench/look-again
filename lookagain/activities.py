"""Every activity of the workflow, by the name it is registered under. Each file has one part of the work:

  activities_approve.py    the parts list, the offers, the line matcher, the approval and its receipts
  activities_order.py      placing one order line, and looking up an order whose answer was lost
  activities_cards.py      the questions to a person
  activities_acks.py       the supplier's acknowledgements
  activities_delivery.py   deliveries, late parts and the paid expedite
  activities_base.py       the run and instance an activity works for, crash points, the model call
  supplier.py              one supplier call, with its retries

Recorded histories name activities by their function's name: never rename one.
"""

from __future__ import annotations

from .activities_acks import ack_price, reconcile
from .activities_approve import (
    approval_package,
    draft_po,
    expand_bom,
    match_batch,
    read_offer,
    receipts_for,
    record_receipts,
    request_approval,
)
from .activities_cards import (
    ack_card,
    ask_housekeeping,
    card_options,
    replan_card,
    replan_options,
    unknown_card,
    write_card,
)
from .activities_delivery import delivery_status, expedite_order, finish, record_replan
from .activities_order import place_order

ALL = [
    approval_package,
    delivery_status,
    replan_card,
    record_replan,
    expedite_order,
    unknown_card,
    expand_bom,
    read_offer,
    match_batch,
    ack_card,
    draft_po,
    request_approval,
    record_receipts,
    receipts_for,
    place_order,
    write_card,
    ask_housekeeping,
    reconcile,
    finish,
]

# What the exams, the attack checks and the demo also use.
__all__ = ["ALL", "ack_price", "card_options", "replan_options"]
