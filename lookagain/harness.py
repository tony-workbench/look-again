"""Runs the story: starts the worker, kills it hard at a planned point, applies the
simulated world changes while it is down, restarts it, and plays the purchasing
manager and the director (simulated, labelled so in the UI).

  python -m lookagain.harness --mode look_again --run demo-4
  python -m lookagain.harness --all            # the four ways + the no-crash baseline

One run at a time (a kill takes the whole worker down). Results: runs/<run>/result.json
and runs/<run>/trace.jsonl. The parts: harness_options.py (how a run is asked for), harness_run.py
(the faults, as the run goes), harness_people.py (the simulated manager), harness_result.py (result.json).
A run's verdict is PASS or FAIL; BLOCKED when something it needs did not answer, so it never started;
the runs after a blocked one are NOT RUN.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
from typing import Any

import grpc
import httpx
from neo4j.exceptions import DriverError, Neo4jError

from . import config, graph, harness_result, machine, model, run_name, safety, settings, target
from .harness_options import Options, fingerprint, kept
from .harness_people import Manager
from .harness_run import GIVEN_UP, KILL_POINT, Attempt, _read_state, story_changes, supplier_config
from .log import error_code, log
from .version import code_version

__all__ = ["KILL_POINT", "MODES", "Manager", "Worker", "_read_state", "model_reachable", "run_one", "story_changes"]

PY = sys.executable
DAPR_GRPC = settings.text("DAPR_GRPC_PORT")
MODES = ["scratch", "plain", "reapprove", "look_again"]
START_LOOKS, START_LOOK_S = 700, 0.05  # a worker has 35 seconds to say it is up, or why it is not
STOP_WAIT_S = 10
SUPPLIER_WAIT_S = 5

settings.force({"NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost", "DAPR_GRPC_PORT": DAPR_GRPC})


class Worker:
    def __init__(self, run: str, first_env: dict | None = None, env: dict | None = None) -> None:
        self.run, self.n, self.first_env, self.env = run, 0, first_env or {}, env or {}
        self.p: subprocess.Popen | None = None
        self._retried = False

    @property
    def process(self) -> subprocess.Popen:
        if self.p is None:
            raise RuntimeError("the worker was never started")
        return self.p

    def start(self) -> str:
        self.n += 1
        env = {k: v for k, v in settings.for_child().items() if k != "LA_BOOT"}  # a new boot id every start
        env.update(self.env)
        if self.n == 1:
            env.update(self.first_env)  # e.g. the first worker runs the older workflow code
        path = config.RUNS / self.run / f"worker-{self.n}.log"
        with open(path, "w") as out:  # the worker keeps its own copy of the handle
            self.p = subprocess.Popen(
                [PY, "-m", "lookagain.workflow"], cwd=config.ROOT, env=env, stdout=out, stderr=subprocess.STDOUT
            )
        for _ in range(START_LOOKS):
            txt = path.read_text()
            if "worker up, boot" in txt:
                return txt.split("worker up, boot")[1].split()[0]
            if self.p.poll() is not None:
                if not txt.strip() and not self._retried:
                    # it died before writing a line (seen once in a long batch): start it once more
                    self._retried = True
                    self.n -= 1
                    return self.start()
                last = (txt.strip().splitlines() or ["it wrote nothing"])[-1]
                raise RuntimeError(f"worker failed to start: {last}\n{txt}")
            time.sleep(START_LOOK_S)
        self.stop()
        raise RuntimeError("worker did not come up")

    def stop(self) -> None:
        if self.p and self.p.poll() is None:
            self.p.terminate()
            try:
                self.p.wait(STOP_WAIT_S)
            except subprocess.TimeoutExpired:
                self.p.kill()
                self.p.wait()


_started: dict[str, tuple] = {}  # run -> (worker, manager, Dapr client) of the attempt going on


def run_one(mode: str, run: str, **options: Any) -> dict:  # noqa: ANN401  checked by Options
    """One run; `options` are the fields of harness_options.Options. However it ends, its worker and its
    simulated manager are stopped: a worker left behind would take the next run's work."""
    opt = Options(**options)
    run_name.folder(run)  # its files are deleted before it starts
    if (old := kept(run, mode, opt)) is not None:
        return old
    try:
        return _run(mode, run, opt)
    finally:
        worker, mgr, client = _started.pop(run, (None, None, None))
        if mgr:
            mgr.stop.set()
        if worker:
            worker.stop()
        if (config.RUNS / run / GIVEN_UP).exists() and (safety.state() or {}).get("run") == run:
            safety.resume()  # a step that still waited pressed Stop again; the next run starts free
        if mgr and mgr.is_alive():
            mgr.join(5)  # its last call ends before the client under it is closed
        if client:
            client.close()


def _run(mode: str, run: str, opt: Options) -> dict:
    asked = time.time()
    fingerprints = {
        "fingerprint": fingerprint(opt.asked(mode, run)),
        "options_fp": fingerprint(opt.asked(mode, run), code=False),
    }
    model_reachable()
    supplier_is_ours()
    machine.warn_if_busy()
    made_with = harness_result.before(run)
    ended = end_earlier_attempts(run)
    iid = f"{run}-{time.strftime('%H%M%S')}"  # a fresh Dapr instance id per run
    a = _prepare(mode, run, iid, opt, made_with)
    if ended:
        a.note("ended_earlier_attempts", instances=ended)
    elif ended is None:
        a.note("earlier_attempts_not_looked_up")
    ready = time.time()
    status = a.watch()
    return harness_result.build(a, status, made_with, fingerprints, asked, ready)


def _empty_folder(run: str, iid: str) -> None:
    folder = run_name.folder(run)
    if folder.exists():
        for f in folder.iterdir():  # an earlier run's files, Rulegate's store among them
            shutil.rmtree(f) if f.is_dir() else f.unlink()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"live-{iid}").write_text("started by this attempt")  # before any worker of this attempt starts


def _prepare(mode: str, run: str, iid: str, opt: Options, made_with: dict) -> Attempt:
    """A clean folder, a fresh world at the supplier, an empty graph for the PO, a worker and a manager."""
    if safety.state():  # checked before anything is deleted or started
        raise RuntimeError("the kill switch is on (runs/STOP): python -m lookagain.safety resume")
    _empty_folder(run, iid)
    po = f"24117-{run}"
    world = {"world": run, "cfg": supplier_config(opt)}
    httpx.post(f"{config.DIST_URL}/admin/world", json=world).raise_for_status()
    graph.setup()
    graph.wipe_po(po)
    harness_result.first_record(run, iid, made_with, (opt.live or {}).get("request"))
    client = target.client()
    worker_env = {"LA_RUN_TYPE": made_with["run_type"], **(opt.worker_env or {})}
    worker = Worker(run, {"LA_WORKFLOW_VERSION": "1"} if opt.upgrade else None, worker_env)
    mgr = Manager(client, po, run, opt.manager_delay, [], opt.decision_delay, opt.phone)
    _started[run] = (worker, mgr, client)
    boots = [worker.start()]
    mgr.silent = set(opt.silent or [])  # e.g. ["po_approval"]: the manager stays silent, the deputy answers (rule 8)
    mgr.start()
    planned = opt.kills if opt.kills is not None else [KILL_POINT] if opt.live is None else []
    inp = {
        "run": run,
        "po": po,
        "world": run,
        "mode": mode,
        "guard": mode == "look_again" and opt.guard,
        "kills": planned if opt.crash else [],
        "pauses": [] if opt.crash else [KILL_POINT],
    }
    a = Attempt(run, mode, opt, iid, client, worker, mgr, inp, boots)
    a.note("start", instance=iid)
    return a


def supplier_is_ours() -> None:
    """The supplier says which code it runs: an old server left running would answer for the new code."""
    r = httpx.get(f"{config.DIST_URL}/health", timeout=SUPPLIER_WAIT_S)
    said = r.json() if r.status_code == 200 else {}
    if said.get("service") != "supplier":
        raise RuntimeError(
            "Another program, or an older supplier, answers at the supplier's address: scripts/stack.sh down, then up."
        )
    if said.get("commit") != code_version()["commit"]:
        log("supplier_runs_other_code", "warning", supplier=said.get("commit"), here=code_version()["commit"])


def end_earlier_attempts(run: str) -> list[str] | None:
    """Terminate every instance of this run still open from an earlier attempt, before this one starts:
    a worker would otherwise replay it alongside the new attempt."""
    ids = safety._safe(lambda: safety._instances(run, ("RUNNING", "PENDING", "SUSPENDED")), None)
    if not ids:
        return ids  # None: the engine could not be asked (recorded by the caller)
    client = target.client()
    for i in ids:
        try:
            client.terminate_workflow(i)
        except Exception as e:  # noqa: BLE001  ended meanwhile
            log("terminate_refused", "warning", run=run, instance=i, code=error_code(e))
    return ids


_model_ok: list = []


def model_reachable() -> None:
    """With a real model, one small question to each one named before any run: a run whose every model call
    fails would go on with the stand-in's answers and look finished."""
    try:
        services = model.check_settings()
    except settings.SettingError as e:  # a route or a model whose key is missing
        raise RuntimeError(str(e)) from e
    if _model_ok or not model.real():
        return
    if "nasiko" in services.values():
        from . import nasiko

        nasiko.warn_if_token_ends()
    offer = {"dist": "dk", "stock": 1, "unit_price": 1.0, "lead_weeks": 0, "packaging": "Carton"}
    for name in sorted(set(model.models().values()) - {model.STAND_IN}):
        _, meta = model.match_lines([{"line": 1, "qty": 1, "description": "test", "offers": [offer]}], name)
        if meta.get("fallback"):
            raise RuntimeError(
                f"the model ({meta.get('model')} via {meta.get('provider')}) did not answer: "
                f"{meta.get('error') or 'no valid answer'}; no run started"
            )
    _model_ok.append(True)


# What a run needs did not answer. Anything else is a fault of the program and stops it with its own message.
BLOCKED_BY = (grpc.RpcError, httpx.HTTPError, DriverError, Neo4jError, OSError, RuntimeError)


def why_blocked(e: BaseException) -> str:
    if isinstance(e, RuntimeError):  # raised here, with a sentence written for the reader
        return str(e).splitlines()[0]
    return f"{error_code(e)}: a service did not answer; start them with scripts/stack.sh up"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", default="look_again", choices=MODES)
    ap.add_argument("--run", type=run_name.argument)
    ap.add_argument("--no-crash", action="store_true", help="baseline: pause at the same point instead")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--manager-delay", type=float, default=1.0)
    ap.add_argument(
        "--hang",
        action="append",
        metavar="KIND:LINE",
        help="make one distributor call hang past the client timeout, e.g. order:150",
    )
    ap.add_argument("--decision-delay", type=float, help="seconds the manager takes on a changed-line ask")
    ap.add_argument(
        "--kill-during-ask",
        type=int,
        metavar="LINE",
        help="also kill the worker while LINE's ask waits on the manager (interrupted handoff)",
    )
    ap.add_argument(
        "--kill",
        action="append",
        metavar="POINT",
        help="kill at this point instead of after_send:123 (read:L, before_send:L, after_send:L); repeatable",
    )
    ap.add_argument(
        "--upgrade",
        action="store_true",
        help="start on the workflow code from before the retry policy, resume on the current code "
        "(run it alone: any worker of the app may pick up another run's instances)",
    )
    ap.add_argument("--kill-on-restart", action="store_true", help="kill the new worker again while it recovers")
    ap.add_argument(
        "--supplier-down",
        type=float,
        default=0,
        metavar="SECONDS",
        help="the supplier answers 503 for this long from the first crash",
    )
    ap.add_argument(
        "--resume", action="store_true", help="keep runs that already finished with the same code, model and options"
    )
    a = ap.parse_args()
    jobs = (
        ([(m, f"s0-{m}", True) for m in MODES] + [(m, f"s0-{m}-baseline", False) for m in MODES])
        if a.all
        else [(a.mode, a.run or f"s0-{a.mode}{'-baseline' if a.no_crash else ''}", not a.no_crash)]
    )
    sys.exit(run_jobs(jobs, a))


def run_jobs(jobs: list[tuple[str, str, bool]], a: argparse.Namespace) -> str | int:
    """Every run in turn, one JSON line each. The exit code is 0 only when all of them passed; a long batch
    watches it, since a run that did not finish is a problem to look at."""
    bad, blocked = [], ""
    for mode, run, crash in jobs:
        if blocked:
            print(json.dumps({"run": run, "verdict": "NOT RUN", "why": blocked}), flush=True)
            continue
        try:
            r = run_one(
                mode,
                run,
                crash=crash,
                manager_delay=a.manager_delay,
                kill_during_ask=a.kill_during_ask,
                hang=a.hang,
                decision_delay=a.decision_delay,
                kills=a.kill,
                kill_on_restart=a.kill_on_restart,
                supplier_down_s=a.supplier_down,
                resume=a.resume,
                upgrade=a.upgrade,
            )
        except TimeoutError as e:  # it started and did not end in time
            print(json.dumps({"run": run, "verdict": "FAIL", "why": str(e)}), flush=True)
            bad.append(run)
            continue
        except BLOCKED_BY as e:
            blocked = why_blocked(e)
            print(json.dumps({"run": run, "verdict": "BLOCKED", "why": blocked}), flush=True)
            continue
        out = r["output"] or {}
        row = {k: r.get(k) for k in ("run", "verdict", "status", "seconds", "instances", "failure", "foreign_workers")}
        row |= {"resumed_at": out.get("resumed_at"), "asked": out.get("asked_lines"), "orders": len(r["orders"])}
        print(json.dumps(row), flush=True)
        if r.get("verdict", harness_result.verdict(r)) != "PASS":
            bad.append(run)
    if blocked:
        return f"blocked: {blocked}"
    return f"did not finish cleanly: {', '.join(bad)}" if bad else 0


if __name__ == "__main__":
    main()
