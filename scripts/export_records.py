"""Save what Relate and Rulegate hold for a run, read from each one, next to the run's records.

  python scripts/export_records.py s0-look_again

runs/<run>/relate.json    every node of the run's PO in Relate's graph and every link touching one,
                          read over Bolt with Cypher (the part vectors are left out: numbers only).
runs/<run>/rulegate.json  everything in the run's Rulegate store (runs/<run>/rules): the rules, each
                          action it was told about, the incidents, and their links.
CrewAI's own record of each task (CrewOutput: task, agent, usage) is written by the run itself, to
runs/<run>/crewai.jsonl (lookagain/crew.py).
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lookagain import config, graph, run_name  # noqa: E402

LEAVE_OUT = {"vector"}  # numbers for search, not facts


def _props(p: dict) -> dict:
    return {k: v for k, v in sorted(p.items()) if k not in LEAVE_OUT}


def relate(run: str) -> dict:
    po = json.loads((config.RUNS / run / "result.json").read_text())["po"]
    q_nodes = (
        "MATCH (n) WHERE n.po = $po OR (n:PO AND n.id = $po) "
        "RETURN elementId(n) AS id, labels(n) AS labels, properties(n) AS props"
    )
    q_links = (
        "MATCH (a)-[r]->(b) WHERE a.po = $po OR b.po = $po OR (a:PO AND a.id = $po) "
        "RETURN elementId(a) AS a, type(r) AS type, elementId(b) AS b"
    )
    nodes = [{"id": n["id"], "labels": n["labels"], "props": _props(n["props"])} for n in graph.run(q_nodes, po=po)]
    links = graph.run(q_links, po=po)
    return {
        "source": "Relate, read over Bolt with Cypher",
        "po": po,
        "queries": [q_nodes, q_links],
        "counts": dict(Counter(n["labels"][0] for n in nodes)),
        "link_counts": dict(Counter(r["type"] for r in links)),
        "nodes": sorted(nodes, key=lambda n: (n["labels"], json.dumps(n["props"], sort_keys=True))),
        "links": sorted(links, key=lambda r: (r["type"], r["a"], r["b"])),
    }


def rulegate(run: str) -> dict:
    from rulegate import store

    with tempfile.TemporaryDirectory() as d:  # a copy: a worker may still hold the store's lock
        shutil.copytree(config.RUNS / run / "rules", Path(d) / "rules")
        db = store.connect(str(Path(d) / "rules"))
        q_nodes = "MATCH (n) RETURN id(n) AS id, labels(n) AS labels, properties(n) AS props"
        q_links = "MATCH (a)-[r]->(b) RETURN id(a) AS a, type(r) AS type, id(b) AS b"
        nodes = [{"id": n["id"], "labels": n["labels"], "props": _props(n["props"])} for n in db.execute(q_nodes)]
        links = [dict(r) for r in db.execute(q_links)]
        store.release(db)
    return {
        "source": "Rulegate's store for the run, read with Cypher",
        "queries": [q_nodes, q_links],
        "counts": dict(Counter(n["labels"][0] for n in nodes)),
        "link_counts": dict(Counter(r["type"] for r in links)),
        "nodes": sorted(nodes, key=lambda n: n["id"]),
        "links": sorted(links, key=lambda r: (r["a"], r["type"], r["b"])),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("runs", nargs="+", type=run_name.finished, metavar="run")
    for run in ap.parse_args().runs:
        for name, fn in (("relate", relate), ("rulegate", rulegate)):
            out = fn(run)
            (config.RUNS / run / f"{name}.json").write_text(json.dumps(out, indent=1, default=str) + "\n")
            print(run, name, out["counts"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
