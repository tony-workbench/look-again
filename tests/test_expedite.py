"""Paying to expedite an order: Stop holds every try, and one answer of the manager pays at most once. The world is
test_place_order's: Relate is a stand-in, Rulegate a real store. The supplier's own calls and retries run here."""

import httpx
import pytest
from test_place_order import delivery, world  # noqa: F401  a fixture

from lookagain import activities as A
from lookagain import config, rules, safety, supplier, trace

real_call = supplier.call  # test_place_order's world replaces it


class Supplier:
    """Answers each POST with the next of `answers`; what a GET shows is in `row`."""

    def __init__(self):
        self.answers, self.row, self.posts = [], {}, 0

    def request(self, method, url, **kw):
        about = httpx.Request(method, f"http://supplier{url}")
        if method == "GET":
            return httpx.Response(200, json={"orders": [delivery(**self.row)]}, request=about)
        self.posts += 1
        got = self.answers.pop(0)
        if got == "lost":
            raise httpx.ReadTimeout("no answer")
        return httpx.Response(got, json={"charged_usd": 10.0}, request=about)


@pytest.fixture
def shop(world, monkeypatch):  # noqa: F811
    s = Supplier()
    s.run, s.held_at = world.run, []
    monkeypatch.setattr(supplier, "call", real_call)
    monkeypatch.setattr(supplier, "http", lambda: s)
    monkeypatch.setattr(config, "TIME_SCALE", 1000.0)
    rules.note(world.db, "approve.expedite", rules.target(7, "dk"), "the manager agreed to expedite line 7")
    return s


def expedite(shop, **more):
    inp = {"run": shop.run, "instance": "i", "po": "PO", "world": "w", "line": 7, "guard": True, "fee_per_unit": 1.0}
    orders = [{"order_id": 1, "qty": 10, "received": 0, "dist": "dk"}]
    return A.expedite_order(None, {**inp, "orders": orders, **more})["orders"][0]


def stop_after(shop, monkeypatch, posts, meanwhile):
    """Stop is pressed once that many requests went out; `meanwhile` happens before it is released."""

    def wait(*a, **k):
        if shop.posts != posts or shop.held_at:
            return False
        shop.held_at.append(shop.posts)
        meanwhile()
        return True

    monkeypatch.setattr(safety, "wait_while_stopped", wait)


def test_stop_holds_a_repeated_try_too(shop, monkeypatch):
    shop.answers = [503, 200]
    stop_after(shop, monkeypatch, 1, lambda: None)
    assert expedite(shop)["how"] == "sent" and shop.held_at == [1] and shop.posts == 2


@pytest.mark.parametrize(
    ("row", "how"), [({"expedites": 1}, "found_by_lookup"), ({"received": 10}, "arrived_meanwhile")]
)
def test_what_changed_while_stop_held_the_repeat_is_not_paid_for(shop, monkeypatch, row, how):
    shop.answers = [503, 200]
    stop_after(shop, monkeypatch, 1, lambda: shop.row.update(row))
    assert expedite(shop)["how"] == how and shop.posts == 1


def test_the_same_answer_delivered_twice_pays_once(shop):
    """The worker sent on the manager's "resend", got no answer and died before the engine had the result."""
    shop.answers = ["lost", "lost", 200]
    assert expedite(shop)["how"] == "unknown" and shop.posts == 1
    again = {"after_check": {"1": "resend"}, "confirmation": {"1": "unknown_exp_1_0"}}
    assert expedite(shop, **again)["how"] == "unknown" and shop.posts == 2
    assert expedite(shop, **again)["how"] == "unknown" and shop.posts == 2
    assert expedite(shop, **{**again, "confirmation": {"1": "unknown_exp_1_1"}})["how"] == "sent" and shop.posts == 3


def test_an_answer_counts_as_used_from_the_moment_the_request_goes_out(shop):
    about = {"order_id": 1, "how": "sending", "confirmation": "unknown_exp_1_0"}
    trace.emit(shop.run, "i", "step", "expedite", line=7, **about)  # killed right after this record
    again = {"after_check": {"1": "resend"}, "confirmation": {"1": "unknown_exp_1_0"}}
    assert expedite(shop, **again)["how"] == "unknown" and shop.posts == 0


@pytest.mark.parametrize("shows_at", [1, 3])
def test_an_expedite_that_landed_before_a_kill_is_found_and_nobody_is_asked(shop, monkeypatch, shows_at):
    """An earlier worker paid and died. The lookups before anything else find it, a late one too."""
    monkeypatch.setattr(config, "LATE_LANDING_RECHECKS", 3)
    trace.emit(shop.run, "i", "step", "expedite", line=7, order_id=1, how="sending")
    looks, ask = [], shop.request

    def request(method, url, **kw):
        looks.append(method)
        shop.row = {"expedites": int(len(looks) >= shows_at)}
        return ask(method, url, **kw)

    monkeypatch.setattr(shop, "request", request)
    assert expedite(shop)["how"] == "found_by_lookup" and looks == ["GET"] * shows_at


@pytest.mark.parametrize("record", ["sent", "found_by_lookup", "confirmed_by_person"])
def test_an_expedite_our_record_says_is_paid_is_not_paid_again_while_the_page_lags(shop, monkeypatch, record):
    """The step runs again for the line's other order, or after a kill, and the supplier's page does not show the charge."""
    monkeypatch.setattr(config, "LATE_LANDING_RECHECKS", 3)
    looks, ask = [], shop.request
    monkeypatch.setattr(shop, "request", lambda m, url, **kw: looks.append(m) or ask(m, url, **kw))
    trace.emit(shop.run, "i", "step", "expedite", line=7, order_id=1, how=record, charged_usd=10.0)
    got = expedite(shop)
    assert got == {"order_id": 1, "how": "unknown", "recorded_usd": 10.0} and looks == ["GET"] * 4
    assert expedite(shop, after_check={"1": "expired"})["how"] == "unknown_expired"
    assert expedite(shop, after_check={"1": "found"})["how"] == "confirmed_by_person" and shop.posts == 0


def test_a_charge_the_page_shows_late_is_found_and_nobody_is_asked(shop, monkeypatch):
    monkeypatch.setattr(config, "LATE_LANDING_RECHECKS", 3)
    trace.emit(shop.run, "i", "step", "expedite", line=7, order_id=1, how="sent", charged_usd=10.0)
    looks, ask = [], shop.request

    def request(method, url, **kw):
        looks.append(method)
        shop.row = {"expedites": int(len(looks) >= 3)}
        return ask(method, url, **kw)

    monkeypatch.setattr(shop, "request", request)
    assert expedite(shop)["how"] == "found_by_lookup" and looks == ["GET"] * 3


def test_a_second_payment_needs_the_managers_word_that_the_first_was_not_charged(shop):
    from lookagain import replay_checks

    trace.emit(shop.run, "i", "step", "expedite", line=7, order_id=1, how="sent", charged_usd=10.0)
    shop.answers = [200]
    again = {"after_check": {"1": "resend"}, "confirmation": {"1": "unknown_exp_1_0"}}
    assert expedite(shop, **again)["how"] == "sent" and shop.posts == 1
    assert expedite(shop, **again)["how"] == "unknown" and shop.posts == 1  # the same answer pays once
    told = replay_checks.expedites(replay_checks.Story(trace.read(shop.run)))
    assert told["expedites_paid"] == 2 and told["expedites_paid_twice"] == []
    trace.emit(shop.run, "i", "step", "expedite", line=7, order_id=1, how="sending")
    trace.emit(shop.run, "i", "step", "expedite", line=7, order_id=1, how="sent", charged_usd=10.0)
    told = replay_checks.expedites(replay_checks.Story(trace.read(shop.run)))
    assert told["expedites_paid_twice"] == ["line 7: order 1 expedited twice"]
