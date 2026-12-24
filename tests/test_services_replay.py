"""The replay check from the command line: its exit code and its last line, for a good run and for each
way a run can be wrong."""

import json

import pytest

from lookagain import config, replay, trace

APPROVED = {
    "line": 7,
    "unit_price": 10.0,
    "qty": 100,
    "ppv": 0.05,
    "packaging": "Carton",
    "moq": 1,
    "limits": [{"dist": "dk", "qty": 100, "max_price": 10.5}],
    "expires": 9e9,
}
OFFER = {"dist": "dk", "unit_price": 10.0, "stock": 500, "packaging": "Carton", "moq": 1, "status": "Active"}


def record(run, *, price=10.0, sends=1, approved=True, read=10.0, asked=False):
    """A small whole run without Rulegate: one line approved, read and sent."""
    i = f"{run}-120000"
    if approved:
        trace.emit(run, i, "relate", "save_receipts", receipts=[APPROVED], version=1)
    trace.emit(run, i, "step", "read_offer:pre_order", line=7, offer={**OFFER, "unit_price": read})
    if asked:
        trace.emit(run, i, "relate", "ask_create", line=7, reason="CHANGED_LINE")
    for n in range(sends):
        trace.emit(run, i, "step", "submit_order", line=7, dist="dk", qty=100, unit_price=price, order_id=n + 1)


def save(run, **result):
    row = {"line": 7, "dist": "dk", "po": "PO", "customer_ref": "PO-L007-dk", "order_id": 1}
    body = {"run": run, "status": "COMPLETED", "po": "PO", "orders": [row], **result}
    (config.RUNS / run / "result.json").write_text(json.dumps(body))


def said(capsys, *argv):
    with pytest.raises(SystemExit) as e:
        replay.main(list(argv))
    return e.value.code, capsys.readouterr().out


def test_a_good_run_says_ok_with_its_time_window_commit_and_model(capsys):
    record("rp-good")
    save("rp-good", commit="abc123", dirty=True, model="gemini-4-hydrogen")
    code, out = said(capsys, "rp-good", "--supplier-saved")
    assert code == 0 and out.splitlines()[-1] == "OK"
    assert "commit abc123 with local changes, model gemini-4-hydrogen" in out
    assert out.count("Z to 20") == 1  # first and last record, in UTC


def test_an_empty_trace_is_a_problem_and_not_a_pass(capsys):
    trace.path("rp-empty").write_text("")
    save("rp-empty")
    code, out = said(capsys, "rp-empty")
    assert (
        code == 1 and out.splitlines()[-1] == "PROBLEMS FOUND" and "the trace has no records of the run's work" in out
    )


def test_a_finished_run_whose_trace_has_no_order_is_a_problem(capsys):
    record("rp-noorder", sends=0, approved=False)
    save("rp-noorder")
    code, out = said(capsys, "rp-noorder")
    assert code == 1 and "no order was sent or found" in out


def test_a_guarded_run_without_one_rulegate_check_is_a_problem(capsys):
    record("rp-nocheck")
    trace.emit("rp-nocheck", "i", "rules", "note", act_kind="approve", target="PO", text="approved")
    code, out = said(capsys, "rp-nocheck")
    assert code == 1 and "Rulegate decided nothing" in out


@pytest.mark.parametrize(
    ("name", "how", "words"),
    [
        ("dear", {"price": 11.0, "read": 11.0, "asked": True}, "not covered by an approval: 1"),
        ("no-approval", {"approved": False}, None),
        ("twice", {"sends": 2}, "sent again without a lookup"),
        ("changed", {"read": 20.0}, "the manager was not asked"),
        ("other-price", {"price": 9.0}, "ordered at USD 9.0, read USD 10.0"),
    ],
)
def test_each_wrong_run_exits_1_and_says_why(capsys, name, how, words):
    record(f"rp-{name}", **how)
    if words is None:  # one approval elsewhere: this run records an approval per line
        trace.emit(f"rp-{name}", "i", "relate", "save_receipts", receipts=[{**APPROVED, "line": 8}], version=1)
        words = "no approval recorded for this line"
    code, out = said(capsys, f"rp-{name}")
    assert code == 1 and out.splitlines()[-1] == "PROBLEMS FOUND" and words in out


def test_an_edited_record_exits_1(capsys):
    record("rp-edit")
    p = trace.path("rp-edit")
    p.write_text(p.read_text().replace('"unit_price": 10.0, "order_id"', '"unit_price": 9.5, "order_id"'))
    code, out = said(capsys, "rp-edit")
    assert code == 1 and "does not match its hash (edited)" in out


def test_an_order_missing_at_the_supplier_exits_1(capsys):
    record("rp-gone")
    save("rp-gone", orders=[])
    code, out = said(capsys, "rp-gone", "--supplier-saved")
    assert code == 1 and "missing from supplier snapshot" in out


def test_a_comparison_asked_for_and_not_made_is_not_ok(capsys):
    record("rp-nasiko")
    save("rp-nasiko")
    code, out = said(capsys, "rp-nasiko", "--nasiko-saved")
    assert code == 1 and "NOT COMPARED WITH NASIKO" in out


def test_the_records_of_the_console_and_the_harness_are_not_another_worker():
    record("rp-boots")
    trace.emit("rp-boots", "i", "model", "match_lines", lines=[1, 2])
    trace.emit("rp-boots", "i", "console", "answer")
    r = replay.check("rp-boots")
    assert r["model_batches_redone"] == [] and r["ok"]
