"""How fast the console and the simulated supplier answer: idle, during one run, and during three at once.

  scripts/stack.sh up && . runs/ports.sh       # when LA_PORT_OFFSET is set
  python scripts/response_times.py --out times.json

It starts a console of its own, makes one run so the pages have something to show, and then asks every route in turn,
one request at a time, while nothing runs, while one order runs and while three do. The supplier is asked the same way
from beside the runs. The stand-in answers in the model's place, so this says nothing about a model's time. Everything
is on one computer: no network is in these numbers. The console draws one run; the others are only load.

Three runs at once are more than this set-up is made for (harness.py: one run at a time). They share one supplier, whose
scaled time limit is 0.3 s, and one Stop switch, and a run's rules can be open in one worker only. That stage shows how
the services answer under such a load, for TOGETHER_S; how each run ended is written beside the times.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections import Counter, defaultdict
from collections.abc import Callable
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from code_id import code_sha256  # noqa: E402
from step_times import percentile  # noqa: E402

from lookagain import config, machine, safety, settings, target, trace, web_state  # noqa: E402
from lookagain.bom import BOM  # noqa: E402
from lookagain.redact import redact  # noqa: E402

PAUSE_S = 0.05  # between two requests of one asker
IDLE_S = 40.0
FINISH_S = 300.0  # one run alone takes about 70
TOGETHER_S = 90.0
PROBE = "response-times"  # the supplier's world the probes ask in
LIMITS = (
    "One computer, no network between the parts, the stand-in in the model's place and a simulated supplier. "
    "One request at a time beside the runs, so this is the time of an answer, not how many can be served."
)
Samples = dict[str, list[float]]


def console_routes(run: str) -> dict[str, str]:
    return {
        "GET /health": "/health",
        "GET /api/live": "/api/live",
        "GET /api/inbox": "/api/inbox",
        "GET /api/asks": "/api/asks",
        "GET /api/runs": "/api/runs",
        "GET /api/trace/{run}": f"/api/trace/{run}",
        "GET /api/board/{run}": f"/api/board/{run}",
        "GET /api/audit/{run}": f"/api/audit/{run}",
        "GET /": "/",
    }


def supplier_routes() -> dict[str, str]:
    return {
        "GET /products/{part}": f"/products/{BOM[0].mpn}?line={BOM[0].line}",
        "GET /orders (lookup)": f"/orders?po={PROBE}&line={BOM[0].line}",
    }


class Asker(threading.Thread):
    """Asks its routes in turn until told to stop. An answer that is not 200 is counted, not timed."""

    def __init__(self, base: str, routes: Callable[[], dict[str, str]], headers: dict[str, str]) -> None:
        super().__init__(daemon=True)
        self.base, self.routes, self.headers = base, routes, headers
        self.ms: Samples = defaultdict(list)
        self.failed: Counter[str] = Counter()
        self.done = threading.Event()

    def run(self) -> None:
        with httpx.Client(base_url=self.base, headers=self.headers, timeout=30, trust_env=False) as c:
            while not self.done.is_set():
                for name, path in self.routes().items():
                    self._ask(c, name, path)
                    self.done.wait(PAUSE_S)

    def _ask(self, c: httpx.Client, name: str, path: str) -> None:
        began = time.perf_counter()
        try:
            status = str(c.get(path).status_code)
        except httpx.HTTPError as e:
            status = type(e).__name__
        if status == "200":
            self.ms[name].append((time.perf_counter() - began) * 1000)
        else:
            self.failed[f"{name}: {status}"] += 1


def summed(ms: Samples) -> dict[str, dict[str, float]]:
    return {
        k: {
            "count": len(v),
            "p50_ms": round(percentile(v, 0.5), 1),
            "p95_ms": round(percentile(v, 0.95), 1),
            "max_ms": round(max(v), 1),
        }
        for k, v in sorted(ms.items())
        if v
    }


def in_the_runs(runs: list[str]) -> Samples:
    """The supplier calls the workers made themselves, answered with 200, from the runs' traces."""
    out: Samples = defaultdict(list)
    for run in runs:
        for t in trace.read(run):
            if t["kind"] == "tool" and t["status"] == "200" and t.get("ms") is not None:
                out[t["name"].split(":")[0]].append(float(t["ms"]))
    return out


def _start(run: str) -> subprocess.Popen:
    """One order without a crash, with its worker in a process group of its own, so both can be stopped together."""
    code = "import sys; from lookagain import harness; harness.run_one('look_again', sys.argv[1], crash=False)"
    log = config.RUNS / "logs" / "response-times-runs.log"
    with log.open("ab") as out:
        return subprocess.Popen(
            [sys.executable, "-c", code, run], cwd=ROOT, stdout=out, stderr=out, start_new_session=True
        )


def _stop(run: str, p: subprocess.Popen) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):  # it is over already; macOS says the second
        os.killpg(p.pid, signal.SIGKILL)
    p.wait()
    for i in safety._instances(run, ("RUNNING", "PENDING", "SUSPENDED")):
        with contextlib.suppress(Exception):  # it ended in the meantime
            target.client().terminate_workflow(i)


def _ended(run: str, limit_s: float) -> dict:
    """How a run ended, and what the supplier's own book holds of it."""
    f = config.RUNS / run / "result.json"
    r = json.loads(f.read_text()) if f.exists() else {}
    book = httpx.get(f"{config.DIST_URL}/admin/orders", params={"world": run}, timeout=30).raise_for_status()
    lines = Counter((o["line"], o["dist"]) for o in book.json()["orders"])
    return {
        "run": run,
        "status": r.get("status") or f"stopped after {limit_s:.0f} s",
        "failure": redact(str(r["failure"])).split(": /")[0] if r.get("failure") else None,
        "seconds": r.get("seconds"),
        "orders": sum(lines.values()),
        "twice": sum(n - 1 for n in lines.values()),
        "stops": len(list((config.RUNS / run).glob("stop-*.json"))),
    }


def run_together(names: list[str], limit_s: float = FINISH_S) -> list[dict]:
    """These runs at once, each without a crash. What has not ended by the limit is stopped."""
    began = {n: _start(n) for n in names}
    until = time.monotonic() + limit_s
    try:
        while any(p.poll() is None for p in began.values()) and time.monotonic() < until:
            time.sleep(0.5)
    finally:
        for n, p in began.items():
            _stop(n, p)
        if (safety.state() or {}).get("run") in names:
            safety.resume()
    return [_ended(n, limit_s) for n in names]


def stage(name: str, runs: list[str], shown: str, limit_s: float = FINISH_S) -> dict:
    """Ask everything while these runs go; with none, for IDLE_S."""
    if runs:
        shown = runs[0]
        web_state.remember(shown, None)
    console = Asker(f"http://127.0.0.1:{config.WEB_PORT}", lambda: _ready(shown), {})
    supplier = Asker(config.DIST_URL, supplier_routes, {"X-World": PROBE})
    before = machine.computer()
    for a in (console, supplier):
        a.start()
    ended = run_together(runs, limit_s) if runs else (time.sleep(IDLE_S) or [])
    after = machine.computer()
    for a in (console, supplier):
        a.done.set()
    for a in (console, supplier):
        a.join(60)
    print(f"{name}: {sum(map(len, console.ms.values()))} console answers", file=sys.stderr, flush=True)
    return {
        "stage": name,
        "runs": ended,
        "load_1m": [before["load_1m"], after["load_1m"]],
        "console": summed(console.ms),
        "supplier_beside_the_runs": summed(supplier.ms),
        "supplier_calls_of_the_runs": summed(in_the_runs(runs)),
        "failed": dict(console.failed + supplier.failed),
    }


def _ready(run: str) -> dict[str, str]:
    """The routes about one run only once its trace is there."""
    routes = console_routes(run)
    there = (config.RUNS / run / "trace.jsonl").exists()
    return routes if there else {k: v for k, v in routes.items() if "{run}" not in k}


def measure() -> list[dict]:
    first = run_together(["times-first"])
    if first[0]["status"] != "COMPLETED":
        raise SystemExit(f"the first run did not finish: {first[0]['status']}")
    web_state.remember("times-first", None)
    return [
        stage("idle", [], "times-first"),
        stage("one run", ["times-one"], ""),
        stage("three runs at once", ["times-a", "times-b", "times-c"], "", TOGETHER_S),
    ]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True, type=Path)
    a = ap.parse_args()
    settings.without_a_model()  # this measures with the stand-in
    settings.put("LA_RUN_TYPE", "check")
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))  # so that what it started is stopped too
    started, code = time.time(), code_sha256()
    world = {"world": PROBE, "cfg": {}}
    httpx.post(f"{config.DIST_URL}/admin/world", json=world, timeout=30).raise_for_status()
    log = (config.RUNS / "logs" / "response-times-console.log").open("ab")
    console = subprocess.Popen([sys.executable, "-m", "lookagain.web"], cwd=ROOT, stdout=log, stderr=log)
    try:
        stages = measure()
    finally:
        console.terminate()
        console.wait(20)
        log.close()
    out = {
        **machine.stamp(started, time.time()),
        **machine.model_in_use(),
        "code_sha256": code,
        "limits": LIMITS,
        "stages": stages,
    }
    for s in stages:
        print(f"\n{s['stage']}: load {s['load_1m']}, failed {s['failed'] or 'none'}")
        for part in ("console", "supplier_beside_the_runs", "supplier_calls_of_the_runs"):
            for name, x in s[part].items():
                print(f"  {name:28} n={x['count']:<5} P50 {x['p50_ms']:>8} ms  P95 {x['p95_ms']:>8} ms")
    for r in (r for s in stages for r in s["runs"]):
        print(f"  {r['run']}: {r['status']}, {r['orders']} orders, {r['twice']} twice, {r['stops']} Stops")
    alone = stages[1]["runs"][0]
    good = alone["status"] == "COMPLETED" and not any(r["twice"] for s in stages for r in s["runs"])
    print(f"Written to {safety.write_result(a.out, json.dumps(out, indent=1) + chr(10), good)}")
    return 0 if good else 1


if __name__ == "__main__":
    raise SystemExit(main())
