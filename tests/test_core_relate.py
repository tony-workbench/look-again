"""The graph statements and the read-only memory server against a real Relate.

Runs with LA_TEST_RELATE=1 and `relate` on the PATH. It starts a Relate of its own (temporary
folder, free ports, new logins) and stops it afterwards; the one scripts/stack.sh runs is never touched.
"""

import contextlib
import os
import secrets
import shutil
import socket
import subprocess
import time

import pytest
import workflow_sim as sim

from lookagain import bom, config, graph, supplier
from lookagain.memory import Memory
from scripts.stack_services import ask_mcp

pytestmark = pytest.mark.skipif(
    os.environ.get("LA_TEST_RELATE") != "1" or not shutil.which("relate"),
    reason="set LA_TEST_RELATE=1 with relate on the PATH",
)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def ready(ask, server, log):
    """Relate opens its port before it opens the store, so an open port is not enough: it must answer."""
    end = time.monotonic() + 20
    while True:
        assert server.poll() is None, log.read_text()
        try:
            return ask()
        except Exception as e:
            assert time.monotonic() < end, f"relate does not answer ({e!r}): {log.read_text()}"
            time.sleep(0.05)


@pytest.fixture(scope="module", autouse=True)
def own_relate(tmp_path_factory):
    """A writer on Bolt and a read-only MCP server on the same store, as scripts/stack.sh starts them."""
    folder, servers = tmp_path_factory.mktemp("relate"), []
    writer, reader = f"writer:{secrets.token_hex(12)}", f"reader:{secrets.token_hex(12)}"
    bolt, mcp = free_port(), free_port()

    def start(name, auth, ask, *options):
        log = folder / f"{name}.log"
        env = {**os.environ, "RELATE_AUTH": auth}
        command = [shutil.which("relate"), "serve", "--database", str(folder / "graph"), *options]
        with open(log, "w") as out:
            servers.append(subprocess.Popen(command, env=env, stdout=out, stderr=out))
        ready(ask, servers[-1], log)

    with pytest.MonkeyPatch.context() as mp:
        try:
            mp.setattr(config, "NEO4J_URI", f"bolt://127.0.0.1:{bolt}")
            mp.setattr(config, "NEO4J_USER", "writer")
            mp.setattr(config, "NEO4J_PASSWORD", writer.partition(":")[2])
            mp.setattr(config, "NEO4J_DATABASE", None)
            mp.setattr(config, "RELATE_MCP", f"http://127.0.0.1:{mcp}/mcp")
            mp.setattr(config, "RELATE_READ_USER", "reader")
            mp.setattr(config, "RELATE_READ_PASSWORD", reader.partition(":")[2])
            mp.setattr(graph, "_driver", None)
            mp.setenv("LA_MEMORY_VIA", "direct")
            start("bolt", writer, lambda: graph.run("RETURN 1 AS ok"), "--bolt", str(bolt))
            start("mcp", reader, lambda: ask_mcp(mcp, reader), "--read-only=live", "--mcp", str(mcp))
            graph.setup()
            yield
            graph.driver().close()
            for s in servers:  # one that went down in between would show only as "Connection refused"
                assert s.poll() is None, "\n".join(f.read_text() for f in folder.glob("*.log"))
        finally:
            for s in reversed(servers):
                s.terminate()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    s.wait(10)


def test_relate_mcp_is_read_only():
    from lookagain.memory import Memory

    m = Memory()
    assert set(m.tools()) == {"read_cypher", "get_schema"}
    with pytest.raises(PermissionError):
        m.call("write_cypher", {"statement": "CREATE (:ShouldNotExist)"})
    with pytest.raises((PermissionError, RuntimeError)):  # a write through the read tool
        m.read("CREATE (:ShouldNotExist {t: 1})")
    from lookagain import graph

    assert graph.run("MATCH (n:ShouldNotExist) RETURN count(n) AS n")[0]["n"] == 0


def test_memory_refuses_a_server_that_can_write(monkeypatch):
    from lookagain import memory

    monkeypatch.setattr(memory.Memory, "_offered", lambda self: ["read_cypher", "write_cypher", "get_schema"])
    with pytest.raises(PermissionError):
        memory.Memory()


def test_offer_reads_form_a_supersedes_chain_and_changes_are_found():
    from lookagain import graph

    graph.setup()
    po = "PO-TEST-CHAIN"
    graph.wipe_po(po)
    graph.save_bom(
        po,
        "t",
        "look_again",
        [
            {
                "line": 1,
                "mpn": "T-1",
                "manufacturer": "m",
                "kind": "k",
                "package": "p",
                "description": "test battery",
                "qty_per_bike": 1,
                "approved_price": 10.0,
                "ppv": 0.05,
                "alt": False,
                "designators": ["A"],
                "xy": [[0, 0, 0]],
            }
        ],
    )
    o = {"unit_price": 10.0, "stock": 100, "lead_weeks": 0, "packaging": "c", "moq": 1, "fingerprint": "f1"}
    graph.save_offer(po, 1, "dk", o, "approval", 1)
    graph.save_offer(po, 1, "dk", {**o, "stock": 5, "fingerprint": "f2"}, "pre_order", 2)
    ch = graph.changes_since(po, 0)
    assert [(c["line"], c["stock_from"], c["stock_to"]) for c in ch] == [(1, 100, 5)]
    w = graph.why(po, 1)
    assert [r["changed"] for r in w["reads"]] == [False, True]
    assert graph.search_parts(po, "battery")[0]["line"] == 1
    # a read written just now is what the read-only MCP server returns next
    from lookagain.memory import Memory

    graph.save_offer(po, 1, "dk", {**o, "stock": 4, "fingerprint": "f3"}, "pre_order", 3)
    seen = Memory().why(po, 1, min_seq=3)
    assert max(r["seq"] for r in seen["reads"]) == 3
    graph.wipe_po(po)


def test_overlapping_reads_supersede_only_the_newest():
    from lookagain import graph

    graph.setup()
    po = "PO-TEST-OVERLAP"
    graph.wipe_po(po)
    graph.save_bom(
        po,
        "t",
        "look_again",
        [
            {
                "line": 1,
                "mpn": "T-1",
                "manufacturer": "m",
                "kind": "k",
                "package": "p",
                "description": "x",
                "qty_per_bike": 1,
                "approved_price": 10.0,
                "ppv": 0.05,
                "alt": False,
                "designators": ["A"],
                "xy": [[0, 0, 0]],
            }
        ],
    )
    o = {"unit_price": 10.0, "stock": 100, "lead_weeks": 0, "packaging": "c", "moq": 1, "fingerprint": "f1"}
    graph.save_offer(po, 1, "dk", o, "approval", 2)
    graph.save_offer(po, 1, "dk", o, "approval", 1)  # arrives late: older seq, nothing newer to close
    graph.save_offer(po, 1, "dk", {**o, "fingerprint": "f9"}, "pre_order", 3)
    rows = graph.run(
        "MATCH (n:Offer {po: $po})-[:SUPERSEDES]->(o:Offer) RETURN n.seq AS n, o.seq AS o ORDER BY n, o", po=po
    )
    assert [(r["n"], r["o"]) for r in rows] == [(3, 2)]
    open_ = graph.run("MATCH (o:Offer {po: $po}) WHERE o.closedAt IS NULL RETURN o.seq AS s", po=po)
    assert [r["s"] for r in open_] == [3]
    graph.wipe_po(po)


def test_a_rulegate_decision_is_linked_to_its_rule_line_the_offer_and_the_order():
    from lookagain import graph

    graph.setup()
    po = "PO-TEST-DECIDE"
    graph.wipe_po(po)
    graph.save_bom(
        po,
        "t",
        "look_again",
        [
            {
                "line": 1,
                "mpn": "T-1",
                "manufacturer": "m",
                "kind": "k",
                "package": "p",
                "description": "x",
                "qty_per_bike": 1,
                "approved_price": 10.0,
                "ppv": 0.05,
                "alt": False,
                "designators": ["A"],
                "xy": [[0, 0, 0]],
            }
        ],
    )
    o = {"unit_price": 10.0, "stock": 100, "lead_weeks": 0, "packaging": "c", "moq": 1, "fingerprint": "f1"}
    graph.save_offer(po, 1, "dk", o, "pre_order", 1)
    graph.save_decision(
        po,
        1,
        "dk",
        {
            "kind": "order.resend",
            "decision": "do_first",
            "first": ["order.lookup"],
            "why": ["sent before"],
            "rules": ["lookup-before-resend"],
        },
    )
    graph.save_decision(
        po,
        1,
        "dk",
        {"kind": "order.place", "decision": "allow", "first": [], "why": [], "rules": ["approval-before-order"]},
    )
    graph.order_begin(po, 1, "dk", "r", 100, 10.0)
    graph.order_complete(po, 1, "dk", "r", {"order_id": 9}, 100, 10.0, "sent")
    graph.link_order_decision(po, 1, "dk")
    w = graph.why(po, 1)
    assert [(d["decision"], d["rules"]) for d in w["decisions"]] == [
        ("do_first", ["policy/purchasing.md:7"]),
        ("allow", ["policy/purchasing.md:5"]),
    ]
    assert w["orders"][0]["allowed_by"] == "order.place"
    # one query lists, for the line: each decision with its rule line, the PO and the offer it read, and the order it allowed
    assert w["po"] == po and all(len(d["read"]) == 1 and d["read"][0]["dist"] == "dk" for d in w["decisions"])
    on = graph.run("MATCH (d:Decision {po: $po})-[:ON_READ]->(o:Offer) RETURN count(d) AS n", po=po)[0]["n"]
    assert on == 2
    doc = graph.run(
        "MATCH (:Decision {po: $po})-[:BY_RULE]->(:RuleLine)-[:IN]->(d:Document) RETURN DISTINCT d.path AS p", po=po
    )
    assert [r["p"] for r in doc] == ["policy/purchasing.md"]
    graph.wipe_po(po)


def test_parts_search_mixes_words_and_vectors_and_runs_through_the_read_only_mcp_server():
    from lookagain import graph
    from lookagain.bom import BOM
    from lookagain.memory import Memory

    po = f"PO-T-SEARCH-{time.time_ns()}"
    graph.save_bom(po, "t", "look_again", [b.to_dict() for b in BOM])
    try:
        hit = Memory().search(po, "battery pack", 3)
        assert hit[0]["line"] == 131 and set(hit[0]["found_by"]) == {"vector", "words"}
        assert 131 in [h["line"] for h in Memory().search(po, "batteries", 3)]  # no word matches; the vector finds it
        assert Memory().search(po, "zzqx", 3) == []  # nonsense finds nothing
        assert graph.search_parts(po, "battery pack", 3) == hit  # same answer over Bolt
    finally:
        graph.wipe_po(po)


def test_an_ack_that_names_only_the_part_finds_its_line(monkeypatch):
    from lookagain import activities_acks, activities_base, graph
    from lookagain.bom import BOM, BY_LINE

    monkeypatch.setattr(activities_base, "ctxinfo", lambda inp: (inp["run"], "t-unlined-000000"))
    # This test also runs against a fresh graph without any existing purchase orders.
    graph.setup()
    po = f"PO-T-ACK-{time.time_ns()}"
    try:
        graph.save_bom(po, "t", "look_again", [part.to_dict() for part in BOM])
        b = BY_LINE[117]
        line, how = activities_acks._line_for(
            {"run": "t-unlined", "po": po},
            {"order_id": 1, "note": f"Re your PO: {b.description}, {b.qty} pcs confirmed."},
        )
        assert (line, sorted(how)) == (117, ["vector", "words"])
    finally:
        graph.wipe_po(po)


PART = {"mpn": "T", "manufacturer": "m", "kind": "k", "package": "p", "description": "x", "qty_per_bike": 1}
PART |= {"approved_price": 10.0, "ppv": 0.05, "alt": False, "designators": ["A"], "xy": [[0, 0, 0]]}


def test_a_question_is_open_until_it_is_answered_and_keeps_when_it_was_first_shown():
    po = "PO-TEST-ASK"
    graph.wipe_po(po)
    graph.save_bom(po, "t", "look_again", [{**PART, "line": 1}])
    ask = "PO-TEST-ASK-1"
    graph.ask_create(ask, "i-1", "DECISION", po, [1], "line", {"title": "t"})
    try:
        assert graph.ask_open(ask)["id"] == ask
        first = graph.ask_shown(ask)
        assert first and graph.ask_shown(ask) == first
        graph.ask_answer(ask, {"option": "skip"}, "the manager")
        assert graph.ask_open(ask) is None and graph.ask_open("nobody") is None
    finally:
        graph.wipe_po(po)


def test_a_wipe_takes_one_po_whole_and_leaves_the_other():
    for po in ("PO-TEST-W1", "PO-TEST-W2"):
        graph.save_bom(po, "t", "look_again", [{**PART, "line": n} for n in range(1, 40)])
    count = "MATCH (n {po: $po}) RETURN count(n) AS n"
    try:
        graph.wipe_po("PO-TEST-W1")
        assert graph.run(count, po="PO-TEST-W1")[0]["n"] == 0 < graph.run(count, po="PO-TEST-W2")[0]["n"]
    finally:
        graph.wipe_po("PO-TEST-W2")


def test_beginning_an_order_twice_keeps_one_record():
    po = "PO-TEST-ONE"
    graph.wipe_po(po)
    graph.save_bom(po, "t", "look_again", [{**PART, "line": 1}])
    try:
        for _ in range(2):
            graph.order_begin(po, 1, "dk", "ref", 5, 10.0)
        assert graph.order_get(po, 1, "dk")["status"] == "sent"
        for _ in range(2):
            graph.order_complete(po, 1, "dk", "ref", {"order_id": 3}, 5, 10.0, "sent")
        n = graph.run("MATCH (o:Order {po: $po}) RETURN count(o) AS n", po=po)[0]["n"]
        assert n == 1 and graph.order_get(po, 1, "dk")["order_id"] == 3
    finally:
        graph.wipe_po(po)


def test_a_whole_run_keeps_its_record_in_the_graph(monkeypatch):
    """The workflow end to end with every statement sent to Relate, and one line changed on the way."""
    run = f"g{time.time_ns()}"
    monkeypatch.delenv("LA_MODEL", raising=False)
    changes = [{"mpn": bom.BY_LINE[131].mpn, "set": {"stock": 120, "lead_weeks": 52}}]
    eng, _, go = sim.world(monkeypatch, run, supplier=supplier, changes=changes, store=sim.RelateStore())
    done = []

    def before(name, inp):
        if name == "record_receipts" and not done:
            done.append(eng.change())

    eng.before_activity = before
    out, po = go(), f"PO-{run}"
    try:
        assert out["results"]["131"]["decision"] == "split" and out["build"]["clear_to_build"] is True
        kept = graph.run("MATCH (o:Order {po: $po}) RETURN o.line AS line, o.dist AS dist, o.order_id AS id", po=po)
        assert sorted((o["line"], o["dist"], o["id"]) for o in kept) == sorted(
            (o["line"], o["dist"], o["order_id"]) for o in eng.orders()
        )
        why = Memory().why(po, 131)
        assert any(r["changed"] for r in why["reads"]) and why["orders"] and why["decisions"]
    finally:
        graph.wipe_po(po)


def test_two_orders_with_the_same_package_keep_their_own_copy():
    from lookagain import graph

    lines = [
        {**PART, "line": 1, "approved_price": 1.0, "ppv": 0.05, "alt": False, "designators": ["A"], "xy": [[0, 0, 0]]}
    ]
    row = [{"line": 1, "part": "x", "qty": 5, "chosen": {"dist": "dk", "unit_price": 1.0}}]
    for po in ("PO-TEST-PACK-1", "PO-TEST-PACK-2"):
        graph.save_bom(po, "t", "look_again", lines)
        graph.save_package(po, "same-hash", {"lines": 1}, row)
    graph.wipe_po("PO-TEST-PACK-1")
    assert graph.package_lines("PO-TEST-PACK-1", "same-hash") is None
    assert graph.package_lines("PO-TEST-PACK-2", "same-hash") == graph.package_lines("PO-TEST-PACK-2") == row
    graph.wipe_po("PO-TEST-PACK-2")
