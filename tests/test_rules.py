"""Rulegate decides every order of a Look Again run against policy/purchasing.md: approvals that
still cover a line, changes that make them stale, lookups before a resend, and blocks.
No running services: an in-memory Rulegate store."""

import json
import re
import time
from pathlib import Path

import pytest

from lookagain import replay, rules, trace

ROOT = Path(__file__).resolve().parents[1]
RC = {
    "line": 7,
    "unit_price": 10.0,
    "qty": 500,
    "ppv": 0.05,
    "packaging": "carton",
    "moq": 1,
    "limits": json.dumps([{"dist": "dk", "qty": 500, "max_price": 10.5}]),
    "expires": time.time() + 3600,
}
OFFER = {"dist": "dk", "unit_price": 10.0, "stock": 900, "packaging": "carton", "moq": 1, "status": "ACTIVE"}


@pytest.fixture
def db():
    d = rules.connect(":memory:")
    rules.note(d, "approve", rules.target(), "the manager approved the PO")
    return d


def decide(db, kind, where):
    v = rules.check(db, kind, where)
    return v["decision"], v["first"], v["rules"]


def test_nothing_is_ordered_before_an_approval():
    d = rules.connect(":memory:")
    assert decide(d, "order.place", "7/dk") == ("do_first", ["approve"], ["approval-before-order"])


def test_the_po_approval_covers_every_line(db):
    assert decide(db, "order.place", "7/dk")[0] == "allow"
    assert decide(db, "order.place", "161/dk")[0] == "allow"


@pytest.mark.parametrize(
    "change", ["offer.short", "offer.eol", "offer.status", "offer.terms", "offer.price_up", "approval.expired"]
)
def test_a_change_after_the_approval_sends_that_line_only_back_to_the_manager(db, change):
    rules.note(db, change, "131/dk", "what was read")
    v = rules.check(db, "order.place", "131/dk")
    assert (v["decision"], v["first"]) == ("do_first", ["approve"]) and v["why"] == ["what was read"]
    assert decide(db, "order.place", "132/dk")[0] == "allow"
    assert decide(db, "order.place", "13/dk")[0] == "allow"  # 13 is not inside 131


def test_the_managers_answer_covers_both_suppliers_of_a_split(db):
    rules.note(db, "offer.short", "131/dk", "stock 120")
    rules.note(db, "approve", "131", "split")
    assert decide(db, "order.place", "131/dk")[0] == "allow"
    assert decide(db, "order.place", "131/alt")[0] == "allow"
    rules.note(db, "order.place", "131/dk", "sent")  # an order leaves its approval whole
    assert decide(db, "order.place", "131/alt")[0] == "allow"


def test_a_resend_needs_a_lookup_and_each_send_uses_it_up(db):
    assert decide(db, "order.resend", "123/dk") == ("do_first", ["order.lookup"], ["lookup-before-resend"])
    rules.note(db, "order.lookup", "123/dk", "not found")
    assert decide(db, "order.resend", "123/dk")[0] == "allow"
    rules.note(db, "order.resend", "123/dk", "sent")
    assert decide(db, "order.resend", "123/dk")[1] == ["order.lookup"]  # killed again: look up again


@pytest.mark.parametrize(
    "dist,qty,price,record,kind",
    [
        ("alt", 500, 10.0, None, "order.outside"),
        ("dk", 501, 10.0, None, "order.outside"),
        ("dk", 500, 10.51, None, "order.outside"),
        ("dk", 500, 10.0, {"status": "accepted", "order_id": 9}, "order.again"),
        ("dk", 500, 10.0, {"status": "sent"}, "order.resend"),
        ("dk", 500, 10.4, None, "order.place.price_rise"),
        ("dk", 500, 10.0, None, "order.place"),
    ],
)
def test_what_kind_of_order_it_is(dist, qty, price, record, kind):
    assert rules.order_kind(RC, dist, qty, price, record)[0] == kind


def test_outside_the_approval_or_confirmed_before_is_blocked(db):
    assert decide(db, "order.outside", "7/alt") == ("block", [], ["stay-inside-approval"])
    assert decide(db, "order.again", "7/dk") == ("block", [], ["never-order-twice"])


def test_a_price_rise_inside_the_variance_is_ordered_and_noted(db):
    v = rules.check(db, "order.place.price_rise", "140/dk")
    assert v["decision"] == "allow" and v["guides"] == ["tell-price-rise"]


def test_a_price_past_the_variance_goes_back_to_the_manager_not_refused(db):
    v = rules.before_ordering(db, RC, {**OFFER, "unit_price": 12.0}, line=7)
    assert (v["decision"], v["first"]) == ("do_first", ["approve"]) and "USD 12.0" in v["why"][0]
    assert rules.before_ordering(db, RC, {**OFFER, "stock": 100}, line=8)["first"] == ["approve"]
    assert rules.before_ordering(db, RC, OFFER, line=9)["decision"] == "allow"


def test_a_send_recorded_before_it_goes_out_makes_the_next_resend_look_up_again(db):
    rules.note(db, "order.lookup", "7/dk", "not found")
    assert decide(db, "order.resend", "7/dk")[0] == "allow"
    rules.note(db, "order.resend", "7/dk", "sending again")  # then the worker dies mid-send
    assert decide(db, "order.resend", "7/dk")[:2] == ("do_first", ["order.lookup"])


def test_skip_allows_nothing():
    assert rules.limits_for({"qty": 500, "unit_price": 10.0, "ppv": 0.05, "decision_orders": []}) == []
    assert rules.order_kind({**RC, "limits": "[]"}, "dk", 500, 10.0, None)[0] == "order.outside"


def test_a_split_decision_allows_each_supplier_its_own_share():
    lim = rules.limits_for(
        {
            "qty": 500,
            "unit_price": 178,
            "ppv": 0.05,
            "decision_orders": [
                {"dist": "dk", "qty": 120, "unit_price": 178.0},
                {"dist": "alt", "qty": 380, "unit_price": 191.35},
            ],
        }
    )
    assert lim == [{"dist": "dk", "qty": 120, "max_price": 178.0}, {"dist": "alt", "qty": 380, "max_price": 191.35}]


def test_the_changes_are_read_from_the_numbers():
    assert rules.facts(RC, OFFER, 500) == []
    got = {k for k, _ in rules.facts(RC, {**OFFER, "stock": 120, "unit_price": 11.0, "status": "EOL", "moq": 10}, 500)}
    assert got == {"offer.short", "offer.price_up", "offer.eol", "offer.terms"}


def test_every_rule_is_written_where_it_says():
    text = (ROOT / "policy/purchasing.md").read_text().splitlines()
    for r in rules.RULESET["rules"]:
        line = text[r["line"] - 1]
        assert re.sub(r"^\d+\. ", "", line) == r["text"], r["id"]
    # line 6 lists what makes an approval stale: one kind of change for each
    assert {k["id"] for k in rules.RULESET["kinds"] if k.get("parent") == "offer.change"} == {
        "offer.short",
        "offer.eol",
        "offer.status",
        "offer.terms",
        "offer.price_up",
        "approval.expired",
    }


def _run(name, events):
    for kind, nm, kw in events:
        trace.emit(name, "i", kind, nm, **kw)
    return replay.check(name)


def test_replay_makes_every_rulegate_decision_again():
    rc = {k: RC[k] for k in ("line", "unit_price", "qty", "ppv", "packaging", "moq", "limits", "expires")}
    ok = [
        ("relate", "save_receipts", {"version": 1, "receipts": [rc]}),
        ("rules", "note", {"act_kind": "approve", "target": "", "text": "PO"}),
        ("step", "read_offer:pre_order", {"line": 7, "offer": OFFER}),
        (
            "rules",
            "check",
            {
                "line": 7,
                "act_kind": "order.place",
                "target": "7/dk",
                "decision": "allow",
                "rules": ["approval-before-order"],
                "first": [],
            },
        ),
        ("rules", "note", {"line": 7, "act_kind": "order.place", "target": "7/dk", "text": "sending"}),
        ("step", "submit_order", {"line": 7, "dist": "dk", "qty": 500, "unit_price": 10.0, "order_id": 1}),
    ]
    r = _run("rg1", ok)
    assert r["ok"] and r["rulegate"] and r["decisions_checked"] == 1


def test_replay_counts_a_line_the_lookup_found_as_ordered():
    rc = {k: RC[k] for k in ("line", "unit_price", "qty", "ppv", "packaging", "moq", "limits", "expires")}
    found = [
        ("relate", "save_receipts", {"version": 1, "receipts": [rc]}),
        ("rules", "note", {"act_kind": "approve", "target": "", "text": "PO"}),
        ("step", "read_offer:pre_order", {"line": 7, "offer": OFFER}),
        (
            "rules",
            "check",
            {
                "line": 7,
                "act_kind": "order.place",
                "target": "7/dk",
                "decision": "allow",
                "rules": ["approval-before-order"],
                "first": [],
            },
        ),
        ("step", "lookup_order", {"line": 7, "dist": "dk", "found": 1, "found_status": ["processing"]}),
    ]
    r = _run("rg3", found)
    assert not any("never ordered" in w for w in r["decisions_wrong"]), r["decisions_wrong"]


def test_replay_finds_a_change_left_out_and_a_send_rulegate_did_not_allow():
    rc = {k: RC[k] for k in ("line", "unit_price", "qty", "ppv", "packaging", "moq", "limits", "expires")}
    bad = [
        ("relate", "save_receipts", {"version": 1, "receipts": [rc]}),
        ("rules", "note", {"act_kind": "approve", "target": "", "text": "PO"}),
        ("step", "read_offer:pre_order", {"line": 7, "offer": {**OFFER, "stock": 100}}),  # short, not recorded
        (
            "rules",
            "check",
            {
                "line": 7,
                "act_kind": "order.place",
                "target": "7/dk",
                "decision": "allow",
                "rules": ["approval-before-order"],
                "first": [],
            },
        ),
        ("step", "submit_order", {"line": 8, "dist": "dk", "qty": 500, "unit_price": 10.0, "order_id": 1}),
    ]
    r = _run("rg2", bad)
    assert not r["ok"]
    assert any("not in Rulegate's history" in w for w in r["decisions_wrong"])
    assert any("without Rulegate allowing it" in w for w in r["decisions_wrong"])


def test_the_policy_limits_are_written_on_the_lines_they_name():
    lines = (rules.ROOT / "policy" / "purchasing.md").read_text().splitlines()
    lim = rules.RULESET["limits"]
    assert lim["text"] in lines[lim["line"] - 1] and f"{lim['approval_hours']} hours" in lim["text"]
    assert lim["need_text"] in lines[lim["need_line"] - 1] and f"{lim['need_within_weeks']} weeks" in lim["need_text"]
    assert lim["cost_text"] in lines[lim["need_line"] - 1]
    assert rules.APPROVAL_TTL_S == lim["approval_hours"] * 3600


def offer(dist, price, stock=5000, lead=0, **more):
    return {"dist": dist, "unit_price": price, "stock": stock, "lead_weeks": lead, "moq": 1, **more}


def test_rule_7_counts_a_minimum_order_above_the_need_in_full():
    cheap, exact = offer("dk", 0.065, moq=1000), offer("alt", 0.072)
    assert rules.pick_offer([cheap, exact], 600, 3) is exact  # USD 43.20 against USD 65.00
    assert rules.pick_offer([cheap, exact], 950, 3) is cheap  # USD 68.40 against USD 65.00
    assert (rules.order_qty(cheap, 600), rules.full_cost(cheap, 600)) == (1000, 65.0)
    assert rules.order_qty(cheap, 1200) == 1200 and rules.order_qty({"moq": None}, 5) == 5
    # a stock below the minimum order cannot be ordered now, so it does not cover the line
    assert rules.pick_offer([offer("dk", 0.01, stock=700, moq=1000), exact], 600, 3) is exact
    late = [offer("dk", 1.0, stock=0, lead=9, moq=1000), offer("alt", 1.5, stock=0, lead=9)]
    assert rules.pick_offer(late, 600, 3)["dist"] == "alt"  # equally late: USD 900 against USD 1,000


def test_an_approval_allows_the_supplier_it_names_and_no_other():
    rc = {"line": 7, "unit_price": 2.0, "qty": 1000, "need": 600, "ppv": 0.05, "dist": "alt"}
    assert rules.limits_for(rc) == [{"dist": "alt", "qty": 1000, "max_price": 2.1}]
    assert rules.limits_for({**rc, "dist": None})[0]["dist"] == "dk"


def test_rule_8_an_approval_counts_only_from_someone_whose_authority_covers_it():
    assert rules.authority(["purchasing manager"], 500.0) == "ok"
    assert rules.authority(["deputy purchasing manager"], 500.0) == "ok"  # the deputy has the same authority
    assert "director" in rules.authority(["purchasing manager"], 2500.0)
    assert rules.authority(["purchasing manager", "plant controller"], 2500.0) == "ok"
    assert "director" in rules.authority(["purchasing manager"], 0.0, po_total=180000.0)
    assert rules.authority(["shop floor lead"], 0.0) != "ok"
    rc = {
        "line": 7,
        "unit_price": 1.0,
        "qty": 10,
        "ppv": 0.05,
        "authority": rules.authority(["purchasing manager"], 2500.0),
        "limits": [{"dist": "dk", "qty": 10, "max_price": 1.05}],
    }
    kind, why = rules.order_kind(rc, "dk", 10, 1.0, None)
    assert kind == "order.unauthorized" and "director" in why
    db = rules.connect(":memory:")
    rules.note(db, "approve", rules.target(), "the PO")
    assert rules.check(db, kind, rules.target(7, "dk"), why)["decision"] == "block"


def test_replay_works_rule_8_out_again_from_who_signed():
    from lookagain import replay

    rc = {
        "line": 7,
        "unit_price": 1.0,
        "qty": 10,
        "ppv": 0.05,
        "limits": [{"dist": "dk", "qty": 10, "max_price": 1.05}],
        "approvers": ["purchasing manager"],
        "extra_usd": 2500.0,
        "authority": "ok",
        "expires": None,
    }  # "ok" written by a forger
    bad = replay._uncovered([{"line": 7, "ts": 1.0, "dist": "dk", "qty": 10, "unit_price": 1.0}], lambda line, ts: rc)
    assert bad and "director" in bad[0]


def test_rule_7_picks_the_cheapest_offer_that_covers_the_line_in_time():
    dk = {"dist": "dk", "unit_price": 10.0, "stock": 100, "lead_weeks": 0}
    alt = {"dist": "alt", "unit_price": 9.0, "stock": 500, "lead_weeks": 0}
    assert rules.pick_offer([dk, alt], 400, 3) is alt  # dk is short, alt covers it now
    assert rules.pick_offer([dk, {**alt, "stock": 50}], 80, 3) is dk  # both... only dk has 80
    slow = {"dist": "alt", "unit_price": 8.0, "stock": 0, "lead_weeks": 6}
    assert rules.pick_offer([{**dk, "stock": 0, "lead_weeks": 2}, slow], 100, 3)["dist"] == "dk"  # 2 weeks is inside 3
    assert rules.pick_offer([{**dk, "stock": 0, "lead_weeks": 9}, slow], 100, 3) is slow  # none in time: soonest


def test_rule_9_an_expedite_needs_the_answer_for_that_line():
    db = rules.connect(":memory:")
    rules.note(db, "approve", rules.target(), "the PO")
    assert (
        rules.check(db, "order.expedite", rules.target(2, "dk"))["decision"] == "do_first"
    )  # the PO's approval is not enough
    rules.note(db, "approve.expedite", rules.target(2), "manager: expedite")
    assert rules.check(db, "order.expedite", rules.target(2, "dk"))["decision"] == "allow"
    assert rules.check(db, "order.expedite", rules.target(44, "dk"))["decision"] == "do_first"  # only that line


def test_replay_fails_an_expedite_paid_twice_or_without_an_answer():
    _run(
        "x-exp-ok",
        [
            ("rules", "note", {"act_kind": "approve.expedite", "target": "2"}),
            ("step", "expedite", {"line": 2, "order_id": 7, "how": "sent"}),
        ],
    )
    ok = replay.check("x-exp-ok")
    assert ok["expedites_paid"] == 1 and not ok["expedites_paid_twice"] and not ok["expedites_not_allowed"]
    bad = _run(
        "x-exp-bad",
        [
            ("rules", "note", {"act_kind": "approve.expedite", "target": "2"}),
            ("step", "expedite", {"line": 2, "order_id": 7, "how": "sent"}),
            ("step", "expedite", {"line": 2, "order_id": 7, "how": "sent"}),
            ("step", "expedite", {"line": 44, "order_id": 9, "how": "sent"}),
        ],
    )
    assert bad["expedites_paid_twice"] and bad["expedites_not_allowed"] and bad["ok"] is False
    empty = _run(
        "x-exp-empty",
        [
            ("rules", "note", {"act_kind": "approve.expedite", "target": "2"}),
            ("step", "expedite", {"line": 2, "order_id": 7, "how": "sent", "charged_usd": 0.0}),
        ],
    )
    assert empty["expedites_for_nothing"] and empty["ok"] is False  # paid for nothing: the parts were already in


def test_a_per_piece_price_the_model_missed_is_read_by_the_plain_rule():
    """The model once answered no price for 'surcharge applies: USD 0.1944 per unit'; the line then
    went to a person without the card that names the price. A per-piece price is read by the rule."""
    from lookagain.activities_acks import _PER_PIECE

    assert _PER_PIECE.search("Raw-material surcharge applies: USD 0.1944 per unit on this order.").group(1) == "0.1944"
    assert _PER_PIECE.search("USD 1,250.00 per piece").group(1) == "1,250.00"
    assert _PER_PIECE.search("USD 5 freight, price on request") is None


def test_replay_lets_one_allow_and_one_empty_lookup_cover_one_send_each():
    rc = {k: RC[k] for k in ("line", "unit_price", "qty", "ppv", "packaging", "moq", "limits", "expires")}
    send = ("step", "submit_order", {"line": 7, "dist": "dk", "qty": 500, "unit_price": 10.0, "order_id": 1})
    start = [
        ("relate", "save_receipts", {"version": 1, "receipts": [rc]}),
        ("rules", "note", {"act_kind": "approve", "target": "", "text": "PO"}),
        ("step", "read_offer:pre_order", {"line": 7, "offer": OFFER}),
        (
            "rules",
            "check",
            {
                "line": 7,
                "act_kind": "order.place",
                "target": "7/dk",
                "decision": "allow",
                "rules": ["approval-before-order"],
                "first": [],
            },
        ),
        ("rules", "note", {"line": 7, "act_kind": "order.place", "target": "7/dk", "text": "sending"}),
        send,
        ("step", "lookup_order", {"line": 7, "dist": "dk", "found": 0}),
    ]
    r = _run("rg4", start + [send, send])  # two more sends after one allow and one empty lookup
    assert not r["ok"]
    assert len(r["sent_twice"]) == 1 and any("without Rulegate allowing it" in w for w in r["decisions_wrong"])
