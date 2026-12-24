"""Delete what this computer keeps of one run.

  python -m lookagain.forget <run>            # shows what there is, deletes nothing
  python -m lookagain.forget <run> --apply    # deletes it

In this order: the run's workflow instances in Dapr, its order in Relate, its world at the simulated
supplier, and its folder runs/<run> (trace, result, Rulegate's store, worker logs). A run that is still
going is refused, and so is a name that is not a run's. Two copies are not reached from here: spans Nasiko already took (delete the session in
Nasiko), and executions on Diagrid Catalyst (scripts/catalyst.sh python scripts/catalyst_archive.py --help).
"""

from __future__ import annotations

import argparse
import re
import shutil
import sys

import grpc
import httpx
from neo4j.exceptions import DriverError, Neo4jError

from . import config, cypher, graph, run_name, safety, target
from .log import error_code

GOING = ("RUNNING", "PENDING", "SUSPENDED")
ANY_STATE = (*GOING, "COMPLETED", "FAILED", "TERMINATED")
UNREACHABLE = (grpc.RpcError, httpx.HTTPError, DriverError, Neo4jError, OSError)


class StillGoing(RuntimeError):
    pass


def purchase_order(run: str) -> str:
    return f"24117-{run}"


def _workflows(run: str, apply: bool) -> str:
    if safety._instances(run, GOING):
        raise StillGoing(f"{run} is still going: stop it first")
    ids = safety._instances(run, ANY_STATE)
    if apply and ids:
        client = target.client()
        try:
            for i in ids:
                client.purge_workflow(i)
        finally:
            client.close()
    return f"{len(ids)} workflow instances"


def _relate(run: str, apply: bool) -> str:
    po = purchase_order(run)
    n = graph.run("MATCH (n:PO {id: $po}) RETURN count(n) AS n", po=po)[0]["n"]
    for label in cypher.PO_LABELS:  # one kind at a time: each has an index on its PO
        n += graph.run(f"MATCH (n:{label} {{po: $po}}) RETURN count(n) AS n", po=po)[0]["n"]
    if apply and n:
        graph.wipe_po(po)
    return f"{n} nodes"


def _supplier(run: str, apply: bool) -> str:
    r = httpx.get(f"{config.DIST_URL}/admin/orders", params={"world": run}, timeout=10)
    r.raise_for_status()
    if apply:
        httpx.delete(f"{config.DIST_URL}/admin/world/{run}", timeout=10).raise_for_status()
    return f"{len(r.json()['orders'])} orders"


def _folder(run: str, apply: bool) -> str:
    d = run_name.folder(run)
    n = sum(1 for f in d.rglob("*") if f.is_file()) if d.is_dir() else 0
    if apply:
        one_line = re.compile(re.escape(run) + r"-\d+-[a-z]+")  # activities_base.one_at_a_time: run, line, what
        for lock in (config.RUNS / "locks").glob(f"{run}-*"):
            if one_line.fullmatch(lock.name):
                lock.unlink(missing_ok=True)
        if d.is_dir():
            shutil.rmtree(d)
    return f"{n} files"


PLACES = (("Dapr", _workflows), ("Relate", _relate), ("the supplier", _supplier), (config.RUNS.name, _folder))


def forget(run: str, apply: bool) -> dict[str, str]:
    """What each place held. A place that does not answer stops the delete there, so the folder that names
    the run is still here for the next try."""
    run_name.folder(run)  # refused before anything is asked or deleted anywhere
    out = {}
    for name, step in PLACES:
        try:
            out[name] = step(run, apply)
        except UNREACHABLE as e:
            out[name] = f"not reached ({error_code(e)})"
            if apply:
                raise RuntimeError(f"stopped at {name}: {error_code(e)}. Start the services and run it again.") from e
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Delete what this computer keeps of one run.")
    ap.add_argument("run")
    ap.add_argument("--apply", action="store_true", help="delete; without it, only show what there is")
    a = ap.parse_args(argv)
    try:
        found = forget(a.run, a.apply)
    except (RuntimeError, ValueError) as e:
        print(e, file=sys.stderr)
        return 1
    for name, what in found.items():
        print(f"{'deleted' if a.apply else 'found'} in {name}: {what}")
    if not a.apply:
        print("Nothing was deleted. Run it again with --apply to delete.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
