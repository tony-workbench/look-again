"""Runs the story: starts the worker, kills it hard at a planned point, applies the
simulated world changes while it is down, restarts it, and plays the purchasing
manager and the director (simulated, labelled so in the UI).

  python -m lookagain.harness --mode look_again --run demo-4
  python -m lookagain.harness --all            # the four ways + the no-crash baseline

One run at a time (a kill takes the whole worker down). Results: runs/<run>/result.json
and runs/<run>/trace.jsonl.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import threading
import time

import grpc
import httpx

from . import config, graph, safety, target
from .bom import BY_LINE, CRASH_LINE, PRICE_LINE, SHORT_LINE

PY = sys.executable
DAPR_GRPC = os.environ.get("DAPR_GRPC_PORT", "50001")
MODES = ["scratch", "plain", "reapprove", "look_again"]
KILL_POINT = f"after_send:{CRASH_LINE}"

_ENV = {**os.environ, "DAPR_GRPC_PORT": DAPR_GRPC, "NO_PROXY": "127.0.0.1,localhost",
        "no_proxy": "127.0.0.1,localhost"}
os.environ.update({"NO_PROXY": _ENV["NO_PROXY"], "no_proxy": _ENV["no_proxy"], "DAPR_GRPC_PORT": DAPR_GRPC})


def story_changes(world: str) -> dict:
    """What changes in the world while the worker is down (the EB-1 story: battery packs run short, tires rise 4 %)."""
    short, price = BY_LINE[SHORT_LINE], BY_LINE[PRICE_LINE]
    return {"world": world,
            "changes": [{"dist": "dk", "mpn": short.mpn, "set": {"stock": 120, "lead_weeks": 52}},
                        {"dist": "dk", "mpn": price.mpn, "set": {"unit_price": round(price.approved_price * 1.04, 6)}}],
            "cfg": {"late_acks": [118, 119, 120, 121, 122], "dup_acks": [121], "unlined_acks": [117]}}


class Worker:
    def __init__(self, run: str, first_env: dict | None = None, env: dict | None = None):
        self.run, self.n, self.p, self.first_env, self.env = run, 0, None, first_env or {}, env or {}

    def start(self) -> str:
        self.n += 1
        env = {k: v for k, v in _ENV.items() if k != "LA_BOOT"}  # a new boot id every start
        env.update(self.env)
        if self.n == 1:
            env.update(self.first_env)   # e.g. the first worker runs the older workflow code
        log = open(config.RUNS / self.run / f"worker-{self.n}.log", "w")
        self.p = subprocess.Popen([PY, "-m", "lookagain.workflow"], cwd=config.ROOT, env=env,
                                  stdout=log, stderr=subprocess.STDOUT)
        path = config.RUNS / self.run / f"worker-{self.n}.log"
        for _ in range(200):
            txt = path.read_text()
            if "worker up, boot" in txt:
                return txt.split("worker up, boot")[1].split()[0]
            if self.p.poll() is not None:
                if not txt.strip() and not getattr(self, "_retried", False):
                    # it died before writing a line (seen once in a long batch): start it once more
                    self._retried = True
                    self.n -= 1
                    return self.start()
                raise RuntimeError(f"worker failed to start:\n{txt}")
            time.sleep(0.05)
        self.stop()
        raise RuntimeError("worker did not come up")

    def stop(self) -> None:
        if self.p and self.p.poll() is None:
            self.p.terminate()
            try:
                self.p.wait(10)
            except subprocess.TimeoutExpired:
                self.p.kill()
                self.p.wait()


class Manager(threading.Thread):
    """Simulated purchasing manager + director: answers open asks after `delay` seconds.
    Policy: approve the PO; on a changed line pick the cheapest option that keeps the
    build on time; in a whole-PO re-approval decide every changed line the same way."""

    def __init__(self, client, po: str, world: str, delay: float, log: list, decision_delay: float | None = None,
                 phone: bool = False):
        super().__init__(daemon=True)
        self.phone = phone   # a person answers the changed-line questions on the phone inbox
        self.silent: set = set()   # questions (events) the first approver never answers
        self.client, self.po, self.world, self.delay, self.log = client, po, world, delay, log
        self.decision_delay = delay if decision_delay is None else decision_delay
        self.stop = threading.Event()
        self.seen: dict[str, float] = {}

    def run(self) -> None:
        while not self.stop.is_set():
            try:
                for a in graph.asks_open(self.po):
                    if self.phone and a["event"] in ("decision", "replan"):
                        continue
                    if a["event"] in self.silent and a.get("level") in ("manager", "director"):
                        continue   # this approver does not answer; the question waits for the deputy
                    first = self.seen.setdefault(a["id"], time.time())
                    if time.time() - first >= (self.decision_delay if a["event"] == "decision" else self.delay):
                        try:
                            self.answer(a)
                        except Exception as e:  # not delivered: the ask stays open, try again
                            self.log.append({"ts": time.time(), "undelivered": a["id"], "error": repr(e)[:300]})
            except Exception as e:  # keep playing; the log shows it
                self.log.append({"ts": time.time(), "error": repr(e)[:300]})
            time.sleep(0.1)

    def answer(self, a: dict) -> None:
        card, ev = a["card"], a["event"]
        if ev in ("po_approval", "director_approval", "director_line"):
            data = {"approve": True}
        elif ev == "decision":
            opts = card["options_full"]
            ok = [o for o in opts if o["orders"] and o.get("on_time")]
            pick = min(ok, key=lambda o: o["extra_usd"]) if ok else opts[0]
            data = {"option": pick["id"]}
        elif ev == "replan":   # a part arrives after production starts: keep the start date if it can be bought
            opts = card["options_full"]
            ok = [o for o in opts if o.get("on_time")]
            data = {"option": (min(ok, key=lambda o: o["extra_usd"]) if ok else opts[-1])["id"]}
        elif ev.startswith("ack_review_"):   # a price above the approval on the acknowledgement: dispute it
            data = {"option": "dispute"}
        elif ev.startswith("unknown_") and not self.phone:
            # Only the simulation manager can consult the simulator's authoritative book.
            # The worker still performs a fresh supplier lookup before every resend.
            response = httpx.get(f"{config.DIST_URL}/admin/orders", params={"world": self.world})
            response.raise_for_status()
            orders = [o for o in response.json()["orders"] if o["po"] == self.po and o["line"] in a["lines"]]
            if ev.startswith("unknown_exp_"):
                order_id = int(ev.split("_")[2])
                matches = [o for o in orders if o["order_id"] == order_id]
                if len(matches) != 1:
                    return
                found = matches[0]["expedites"] > 0
            else:
                matches = [o for o in orders if o["dist"] == card["order"]["dist"]]
                if len(matches) > 1:
                    return
                found = bool(matches)
            data = {"option": "found" if found else "resend"}
        elif ev == "po_reapproval":
            data = {"approve": True, "decisions": {}}
            for c in card["changed"]:
                now, rc = card["now"][str(c)], card["approved"][str(c)]
                qty = rc["qty"]
                if now["stock"] < qty:
                    alt = httpx.get(f"{config.DIST_URL}/admin/offer",
                                    params={"world": self.world, "mpn": BY_LINE[c].mpn, "dist": "alt"}).json()
                    orders = [{"dist": "dk", "qty": now["stock"], "unit_price": now["unit_price"]},
                              {"dist": "alt", "qty": qty - now["stock"], "unit_price": alt["unit_price"]}]
                    data["decisions"][str(c)] = {"id": "split", "orders": orders}
                else:
                    data["decisions"][str(c)] = {"id": "accept", "orders": [
                        {"dist": "dk", "qty": qty, "unit_price": now["unit_price"]}]}
        else:
            return
        from . import rules
        data["by"] = rules.role(a.get("level"))   # who answers: the role the question waits for now
        self.client.raise_workflow_event(a["instance"], ev, data=data)
        graph.ask_answer(a["id"], data, f"simulated {data['by']}")
        self.log.append({"ts": time.time(), "ask": a["id"], "event": ev, "lines": a["lines"], "answer": data,
                         "asked_at": self.seen[a["id"]]})


def fingerprint(options: dict, code: bool = True) -> str:
    """What a recorded run depends on: the code, the model and how the run was asked for. A run
    with the same fingerprint that finished is kept by --resume instead of being run again.
    code=False leaves the code out: the run as asked for, whatever code ran it."""
    import hashlib
    h = hashlib.sha256()
    if code:
        for f in sorted((config.ROOT / "lookagain").glob("*.py")):
            h.update(f.name.encode() + f.read_bytes())
    h.update(json.dumps({"model": os.environ.get("LA_MODEL"), "via": os.environ.get("LA_MODEL_VIA"),
                         "options": options}, sort_keys=True, default=str).encode())
    return h.hexdigest()[:16]


def _read_state(client, instance: str, *, fetch_payloads: bool):
    """Retry a dropped status read without rescheduling the workflow or its writes."""
    for attempt in range(5):
        try:
            return client.get_workflow_state(instance, fetch_payloads=fetch_payloads)
        except grpc.RpcError as exc:
            if exc.code() != grpc.StatusCode.UNAVAILABLE or attempt == 4:
                raise
            time.sleep(2 ** attempt)


def _status_of(st) -> dict | None:
    """The instance's custom status (JSON written by workflow._status), or None."""
    raw = getattr(st, "serialized_custom_status", None) if st else None
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return {"text": raw}


# A breaker that trips in a run no test planned it for is looked at by the person on duty, who presses
# Resume after this many seconds; a run held longer than HELD_LIMIT_S in all ends as not finished.
OPERATOR_RESUME_S = float(os.environ.get("LA_OPERATOR_RESUME_S", 30))
HELD_LIMIT_S = float(os.environ.get("LA_HELD_LIMIT_S", 900))


def _stop_due(stop: dict, po: str, events: list, run: str) -> bool:
    """Whether the planned Stop should be pressed now."""
    at = stop["at"]
    if at == "restart":
        return any(e["what"] == "restart" for e in events)
    if at.startswith("ask:"):
        line = int(at.split(":")[1])
        return any(a["event"] == "decision" and line in a["lines"] for a in graph.asks_open(po))
    if at == "breaker":
        st = safety.state() or {}   # this run's own breaker, never another batch's
        return st.get("run") == run and st.get("source", "").startswith("breaker:")
    raise ValueError(f"unknown stop point {at}")


def run_one(mode: str, run: str, *, crash: bool = True, manager_delay: float = 1.0,
            timeout: float = float(os.environ.get("LA_RUN_TIMEOUT_S", 2400)), kill_during_ask: int | None = None, hang: list[str] | None = None,
            decision_delay: float | None = None, live: dict | None = None, kills: list[str] | None = None,
            kill_on_restart: bool = False, supplier_down_s: float = 0, guard: bool = True,
            phone: bool = False, resume: bool = False, upgrade: bool = False, stop: dict | None = None,
            worker_env: dict | None = None, down_s: float = 0, expire_while_down: bool = False,
            ack_up: dict | None = None, silent: list[str] | None = None, slips: dict | None = None) -> dict:
    """`live` carries the run's events and boots for the page to follow. By default the
    presenter pulls the plug; explicit `kills` also work in live mode.

    Break-it options: `kills` replaces the planned kill point with any list of points
    (read:L, before_send:L, after_send:L; each fires once, so two points mean two crashes);
    `kill_on_restart` kills the new worker again just after it comes up; `supplier_down_s`
    makes the supplier answer 503 for that many seconds from the first crash; `upgrade` starts the
    run on the workflow code from before the retry policy and restarts it on the current code.
    `stop` presses Stop during the run: {"at": "restart" | "ask:<line>" | "breaker", "hold_s": seconds
    before Resume, "kill": kill and restart the worker while it is stopped}; "breaker" waits for a
    breaker to trip by itself. `worker_env` is added to every worker's environment; `down_s` keeps
    the worker down that long after the first crash; `expire_while_down` makes every approval of the
    PO run out while it is down; `ack_up` ({line: percent}) makes the supplier confirm those lines above
    the ordered price, in a note."""
    asked = {k: v for k, v in locals().items() if k not in ("live", "resume", "timeout")}
    fp, ofp = fingerprint(asked), fingerprint(asked, code=False)
    if resume and live is None:   # finished already, with this code, model and options: keep it
        old = config.RUNS / run / "result.json"
        if old.exists():
            prev = json.loads(old.read_text())
            if prev.get("fingerprint") == fp and prev.get("status") == "COMPLETED":
                print(f"{run}: kept, finished before with the same code, model and options", flush=True)
                return prev
            # LA_KEEP_FINISHED=1: a long batch cut by a fix goes on from where it was cut. A run that
            # finished with the same model and options is kept, and says it ran on earlier code.
            # A result from before options were recorded is kept only if this run is asked with every
            # default option and the result is newer than LA_KEEP_SINCE (an epoch second).
            import inspect
            dflt = {k: v.default for k, v in inspect.signature(run_one).parameters.items() if v.default is not inspect.Parameter.empty}
            plain = all(asked[k] == dflt.get(k) for k in asked if k not in ("mode", "run", "crash"))
            newer = old.stat().st_mtime > float(os.environ.get("LA_KEEP_SINCE", "inf"))
            same = prev.get("options_fp") == ofp or (prev.get("options_fp") is None and plain and newer
                                                     and prev.get("mode") == mode and prev.get("crash") == crash)
            if (os.environ.get("LA_KEEP_FINISHED") == "1" and same and prev.get("status") == "COMPLETED"
                    and not prev.get("foreign_workers") and not prev.get("stale_instances")):
                print(f"{run}: kept, finished before with the same model and options on earlier code", flush=True)
                return {**prev, "kept_from_earlier_code": True}
    model_reachable()
    ended = end_earlier_attempts(run)
    rdir = config.RUNS / run
    if rdir.exists():
        for f in rdir.iterdir():   # an earlier run's files, Rulegate's store among them
            shutil.rmtree(f) if f.is_dir() else f.unlink()
    rdir.mkdir(parents=True, exist_ok=True)
    iid = f"{run}-{time.strftime('%H%M%S')}"   # a fresh Dapr instance id per run
    (rdir / f"live-{iid}").write_text("started by this attempt")   # before any worker of this attempt starts
    po = f"24117-{run}"
    world = run
    # e.g. order:150 hangs once past the client timeout; order:150*3 hangs three times
    # lose:order:140*3 makes three order requests for line 140 time out and never land
    cfg: dict = {}
    for k in hang or []:
        what, k = ("lose", k[5:]) if k.startswith("lose:") else ("hang", k)
        cfg.setdefault(what, {})[k.split("*")[0]] = int(k.split("*")[1]) if "*" in k else 1
    if ack_up:
        cfg["ack_up"] = {str(k): v for k, v in ack_up.items()}
    cfg["slips"] = {str(k): v for k, v in (config.SLIPS if slips is None else slips).items()}   # deliveries that slip (B)
    httpx.post(f"{config.DIST_URL}/admin/world", json={"world": world, "cfg": cfg}).raise_for_status()
    graph.setup()
    graph.wipe_po(po)
    client = target.client()
    worker = Worker(run, {"LA_WORKFLOW_VERSION": "1"} if upgrade else None, worker_env)
    boots = [worker.start()]
    mlog: list = []
    mgr = Manager(client, po, world, manager_delay, mlog, decision_delay, phone)
    mgr.silent = set(silent or [])   # e.g. ["po_approval"]: the manager stays silent, the deputy answers (rule 8)
    mgr.start()
    if safety.state():
        raise RuntimeError("the kill switch is on (runs/STOP): python -m lookagain.safety resume")
    planned = [KILL_POINT] if live is None else []
    inp = {"run": run, "po": po, "world": world, "mode": mode, "guard": mode == "look_again" and guard,
           "kills": (planned if kills is None else kills) if crash else [],
           "pauses": [] if crash else [KILL_POINT]}
    many = live is not None or kill_on_restart or len(inp["kills"]) > 1   # restart after every crash
    instances = [iid]
    events = [{"ts": time.time(), "what": "start", "instance": iid}]
    if ended:
        events.append({"ts": time.time(), "what": "ended_earlier_attempts", "instances": ended})
    elif ended is None:
        events.append({"ts": time.time(), "what": "earlier_attempts_not_looked_up"})
    client.schedule_new_workflow("purchase_run", input=inp, instance_id=iid)
    t0 = time.time()
    crashed = paused = handed = stalled = False
    if live is not None:
        live.update(instance=iid, events=events, boots=boots, t0=t0, worker=worker)
    held = last_stop = 0.0   # time under Stop counts toward neither the timeout nor a stall
    susp = 0.0   # since when the instance has been suspended with no Stop on
    tick = time.time()
    pressed = None   # when the planned Stop (option `stop`) was pressed
    while True:
        if stop and pressed is None and crashed and _stop_due(stop, po, events, run):
            pressed = time.time()
            if stop["at"] != "breaker":
                safety.stop("test", f"Stop pressed at {stop['at']}", run)
            events.append({"ts": pressed, "what": "stop_pressed", "at": stop["at"],
                           "by": (safety.state() or {}).get("source")})
            if stop.get("kill"):   # the worker dies while everything is held
                time.sleep(1.0)
                worker.p.kill()
                worker.p.wait()
                events.append({"ts": time.time(), "what": "crash", "point": "while_stopped", "exit": worker.p.returncode})
                boots.append(worker.start())
                events.append({"ts": time.time(), "what": "restart", "boot": boots[-1], "instance": instances[-1]})
        if pressed and pressed > 0 and time.time() - pressed >= stop.get("hold_s", 6):
            paused_ids = json.loads((rdir / "paused.json").read_text()).get("instances", []) \
                if (rdir / "paused.json").exists() else []
            if (safety.state() or {}).get("run") == run:   # only this run's own Stop is released
                safety.resume()
            events.append({"ts": time.time(), "what": "resumed", "dapr_paused": paused_ids})
            pressed = -1.0
        st_now = safety.state() or {}
        if (not stop and st_now.get("run") == run and st_now.get("source", "").startswith("breaker:")
                and time.time() - st_now.get("at", time.time()) >= OPERATOR_RESUME_S):
            # a breaker tripped that no test planned: the person on duty looks, and presses Resume
            safety.resume()
            events.append({"ts": time.time(), "what": "resumed_by_operator", "after": st_now.get("source"),
                           "why": st_now.get("reason")})
        if safety.state():
            held += time.time() - tick
            last_stop = time.time()
            if held > HELD_LIMIT_S:   # held for good: the run ends here, not finished, instead of waiting forever
                events.append({"ts": time.time(), "what": "held_too_long", "held_s": round(held)})
                for i in reversed(instances):
                    try:
                        client.terminate_workflow(i)
                    except Exception:   # noqa: BLE001  already ended
                        pass
                if (safety.state() or {}).get("run") == run:   # this run's own Stop: the next run starts free
                    safety.resume()
                break
        tick = time.time()
        if time.time() - t0 - held > timeout:
            raise TimeoutError(f"{run} did not finish in {timeout}s")
        st = _read_state(client, instances[-1], fetch_payloads=False)
        if st and st.runtime_status.name in ("COMPLETED", "FAILED", "TERMINATED"):
            break
        if st and st.runtime_status.name == "SUSPENDED" and not safety.state():
            susp = susp or time.time()
            if time.time() - susp > 15:   # Resume was pressed but the engine kept it suspended: press it again
                again = safety.resume_instances(run)   # every suspended instance of this run
                events.append({"ts": time.time(), "what": "resumed_again", "instances": again})
                susp = 0.0
        else:
            susp = 0.0
        moved = max([(rdir / "trace.jsonl").stat().st_mtime if (rdir / "trace.jsonl").exists() else t0]
                    + [e["ts"] for e in events] + [last_stop])
        if time.time() - moved > config.STALL_S:   # nothing happened for a long time: say so, do not hang
            stalled = True
            events.append({"ts": time.time(), "what": "stalled", "quiet_s": round(time.time() - moved, 1)})
            break
        if live is not None and live.get("kill_now"):
            live["kill_now"] = False
            worker.p.kill()
            worker.p.wait()
        if crash and (not crashed or many) and worker.p.poll() is not None:
            first = not crashed
            crashed_before = crashed
            crashed = True
            fired = sorted(rdir.glob("point-*.done"), key=lambda f: f.stat().st_mtime)
            new_marker = fired and fired[-1].stat().st_mtime > (events[-1]["ts"] if crashed_before else 0)
            point = (fired[-1].name[6:-5].replace("-", ":", 1) if new_marker else
                     "manual" if live is not None else "during_restart")
            events.append({"ts": time.time(), "what": "crash", "point": point, "exit": worker.p.returncode})
            if first:
                change = story_changes(world)
                if supplier_down_s:
                    change["cfg"] = {**change.get("cfg", {}), "down_until": time.time() + supplier_down_s}
                httpx.post(f"{config.DIST_URL}/admin/change", json=change).raise_for_status()
                events.append({"ts": time.time(), "what": "world_changed", "simulated": True,
                               **({"supplier_down_s": supplier_down_s} if supplier_down_s else {})})
            if mode == "scratch":  # restart from scratch: a brand-new run of the same PO
                (rdir / f"abandoned-{iid}").write_text("old run thrown away")
                boots.append(worker.start())
                try:
                    client.terminate_workflow(iid)
                except Exception as e:
                    events.append({"ts": time.time(), "what": "terminate_note", "error": str(e)[:200]})
                new = f"{iid}-again"
                (rdir / f"live-{new}").write_text("started by this attempt")
                client.schedule_new_workflow("purchase_run", input={**inp, "kills": []}, instance_id=new)
                instances.append(new)
            else:
                if live is not None:   # the machine stays off for a few seconds, as a reboot would
                    time.sleep(live.get("down_s", 4))
                if first and down_s:   # the machine stays off a while
                    time.sleep(down_s)
                if first and expire_while_down:   # meanwhile the approvals run out (simulated clock)
                    n = graph.run("MATCH (rc:Receipt {po: $po}) SET rc.expires = $t RETURN count(rc) AS n",
                                  po=po, t=time.time() - 1)[0]["n"]
                    events.append({"ts": time.time(), "what": "approvals_expired", "receipts": n, "simulated": True})
                boots.append(worker.start())
                if live is not None:
                    live["kill_now"] = False   # a press while it was down does not kill the new worker
                if kill_on_restart and len(boots) == 2:   # crash again once the new worker has started work
                    tr = rdir / "trace.jsonl"
                    t_wait = time.time()
                    while time.time() - t_wait < 60 and f'"boot": "{boots[-1]}"' not in tr.read_text():
                        time.sleep(0.05)
                    worker.p.kill()
            events.append({"ts": time.time(), "what": "restart", "boot": boots[-1], "instance": instances[-1]})
        if kill_during_ask and crashed and not handed and worker.p.poll() is None:
            # Interrupted handoff: kill the worker while the line's ask waits on the manager,
            # keep it down until the manager has answered, then restart it.
            if any(a["event"] == "decision" and kill_during_ask in a["lines"] for a in graph.asks_open(po)):
                handed = True
                worker.p.kill()
                worker.p.wait()
                point = f"waiting_for_manager:{kill_during_ask}"
                events.append({"ts": time.time(), "what": "crash", "point": point, "exit": worker.p.returncode})
                t1 = time.time()
                answered = lambda: any(m.get("event") == "decision" and kill_during_ask in m.get("lines", [])
                                       for m in mlog)
                tried = lambda: [m for m in mlog if m["ts"] >= t1 and "undelivered" in m]
                while time.time() - t1 < 30 and not answered() and len(tried()) < 2:
                    time.sleep(0.05)
                events.append({"ts": time.time(), "what": "manager_answered_while_down",
                               "delivered": answered(), "refused_tries": len(tried()),
                               "refusal": (tried() or [{}])[0].get("error", "")[:200]})
                boots.append(worker.start())
                events.append({"ts": time.time(), "what": "restart", "boot": boots[-1], "instance": instances[-1]})
        if not crash and not paused and (rdir / f"point-{KILL_POINT.replace(':', '-')}.done").exists():
            paused = True
            events.append({"ts": time.time(), "what": "pause", "point": KILL_POINT})
            httpx.post(f"{config.DIST_URL}/admin/change", json=story_changes(world)).raise_for_status()
            events.append({"ts": time.time(), "what": "world_changed", "simulated": True})
            (rdir / "resume.ok").write_text("go")
        time.sleep(0.2)
    if not stalled:
        events.append({"ts": time.time(), "what": "finished", "status": st.runtime_status.name})
    mgr.stop.set()
    if pressed and pressed > 0 and (safety.state() or {}).get("run") == run:   # ended while held by its own Stop
        safety.resume()
        events.append({"ts": time.time(), "what": "resumed", "at_end": True})
    st = _read_state(client, instances[-1], fetch_payloads=True)
    worker.stop()
    orders = httpx.get(f"{config.DIST_URL}/admin/orders", params={"world": world}).json()["orders"]
    calls = httpx.get(f"{config.DIST_URL}/admin/calls", params={"world": world}).json()["calls"]
    hist = {}
    for iid in instances:
        try:
            hist[iid] = len(client.get_workflow_history(iid))
        except Exception as e:
            hist[iid] = repr(e)
    result = {"run": run, "fingerprint": fp, "options_fp": ofp, "mode": mode, "crash": crash, "po": po, "world": world, "instances": instances,
              "boots": boots, "events": events, "status": "STALLED" if stalled else st.runtime_status.name,
              "output": json.loads(st.serialized_output) if st.serialized_output else None,
              "failure": (f"{st.failure_details.error_type}: {st.failure_details.message}"
                          if st.failure_details else None),
              "custom_status": _status_of(st),   # the run's last live status, as Dapr kept it
              "manager": mlog, "orders": orders, "calls": len(calls), "history_events": hist,
              "seconds": round(time.time() - t0, 1), "time_scale": config.TIME_SCALE,
              "human_scale": config.HUMAN_SCALE, "engine": target.describe(instances[-1])}
    from . import trace as T
    if T._ENDPOINT:
        sent = {}
        for iid in instances:
            s_i = st if iid == instances[-1] else client.get_workflow_state(iid, fetch_payloads=False)
            if T.post(T.frame_spans(run, iid, boots, events, s_i.runtime_status.name if s_i else "UNKNOWN")):
                sent[iid] = T.trace_id(iid)
        result["nasiko_traces"] = sent   # only the traces Nasiko accepted
        try:  # show the run under the look-again agent in Nasiko's dashboard (needs a sign-in)
            from . import nasiko
            nasiko.ensure(nasiko.token(), instances)
        except Exception as e:
            result["nasiko_session"] = f"not registered: {type(e).__name__}"
    rec = target.catalyst_record(instances[-1])
    if rec is not None:
        (rdir / "catalyst.json").write_text(json.dumps(rec, indent=1, default=str))
    # workers that did workflow work for this run (Stop/Resume pressed from this process are "safety")
    seen = {t.get("boot") for t in T.read(run) if t.get("instance") not in (None, "-") and t.get("kind") != "safety"} - {None}
    result["foreign_workers"] = sorted(seen - set(boots))   # another worker of the app took this run's work
    # records of an instance this attempt did not start (an earlier attempt's, replayed): the run is not clean
    result["stale_instances"] = sorted({t["instance"] for t in T.read(run) if t.get("instance") not in (None, "-")
                                        and not any(t["instance"] == i or t["instance"].startswith(i + "-") for i in instances)})
    from . import replay
    rc = replay.check(run)   # the trace checked on its own: hash chain, decisions, approvals, nothing sent twice
    result["replay_check"] = {"ok": rc["ok"], "records": rc["chain"]["records"], "last_hash": rc["chain"]["last_hash"],
                              "chain_problems": len(rc["chain"]["problems"]),
                              "cut_by_kill": len(rc["chain"]["cut_by_kill"]), "decisions_checked": rc["decisions_checked"],
                              "decisions_wrong": rc["decisions_wrong"], "orders_not_covered": rc["orders_not_covered"],
                              "sent_twice": rc["sent_twice"]}
    result["tokens"] = T.token_use(run)   # model tokens by action, and the share of the run's budget
    from . import model as M
    if M.real():   # with a real model, an answer from the stand-in means a model call failed: the run is not clean
        result["stand_in_answers"] = sum(a.get("stand_in", 0) for a in (result["tokens"].get("by_action") or {}).values())
    safety.write_whole(rdir / "result.json", json.dumps(result, indent=1, default=str))
    return result


def end_earlier_attempts(run: str) -> list[str]:
    """Terminate every instance of this run still open from an earlier attempt, before this one starts:
    a worker would otherwise replay it alongside the new attempt."""
    ids = safety._safe(lambda: safety._instances(run, ("RUNNING", "PENDING", "SUSPENDED")), None)
    if not ids:
        return ids   # None: the engine could not be asked (recorded by the caller)
    client = target.client()
    for i in ids:
        try:
            client.terminate_workflow(i)
        except Exception:   # noqa: BLE001  ended meanwhile
            pass
    return ids


_model_ok: list = []


def model_reachable() -> None:
    """With a real model, one small question before any run: a run whose every model call fails would
    go on with the stand-in's answers and look finished."""
    from . import model
    named = os.environ.get("LA_MODEL", "")
    if named and named != "stand-in" and not model.real():
        keys = "ANTHROPIC_API_KEY" if named.startswith("claude") else "GEMINI_API_KEY, or LA_MODEL_VIA=fal and FAL_KEY"
        raise RuntimeError(f"The key for {named} is missing. Set {keys}, or unset LA_MODEL to run without a model.")
    if _model_ok or not model.real():
        return
    _, meta = model.match_lines([{"line": 1, "qty": 1, "description": "test", "offers": [
        {"dist": "dk", "stock": 1, "unit_price": 1.0, "lead_weeks": 0, "packaging": "Carton"}]}])
    if meta.get("fallback"):
        raise RuntimeError(f"the model ({meta.get('model')} via {meta.get('provider')}) did not answer: "
                         f"{meta.get('error') or 'no valid answer'}; no run started")
    _model_ok.append(True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", default="look_again", choices=MODES)
    ap.add_argument("--run")
    ap.add_argument("--no-crash", action="store_true", help="baseline: pause at the same point instead")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--manager-delay", type=float, default=1.0)
    ap.add_argument("--hang", action="append", metavar="KIND:LINE",
                    help="make one distributor call hang past the client timeout, e.g. order:150")
    ap.add_argument("--decision-delay", type=float, help="seconds the manager takes on a changed-line ask")
    ap.add_argument("--kill-during-ask", type=int, metavar="LINE",
                    help="also kill the worker while LINE's ask waits on the manager (interrupted handoff)")
    ap.add_argument("--kill", action="append", metavar="POINT",
                    help="kill at this point instead of after_send:123 (read:L, before_send:L, after_send:L); repeatable")
    ap.add_argument("--upgrade", action="store_true",
                    help="start on the workflow code from before the retry policy, resume on the current code "
                         "(run it alone: any worker of the app may pick up another run's instances)")
    ap.add_argument("--kill-on-restart", action="store_true", help="kill the new worker again while it recovers")
    ap.add_argument("--supplier-down", type=float, default=0, metavar="SECONDS",
                    help="the supplier answers 503 for this long from the first crash")
    ap.add_argument("--resume", action="store_true",
                    help="keep runs that already finished with the same code, model and options")
    a = ap.parse_args()
    jobs = ([(m, f"s0-{m}", True) for m in MODES] + [(m, f"s0-{m}-baseline", False) for m in MODES]) if a.all \
        else [(a.mode, a.run or f"s0-{a.mode}{'-baseline' if a.no_crash else ''}", not a.no_crash)]
    bad = []
    for mode, run, crash in jobs:
        r = run_one(mode, run, crash=crash, manager_delay=a.manager_delay, kill_during_ask=a.kill_during_ask,
                    hang=a.hang, decision_delay=a.decision_delay, kills=a.kill,
                    kill_on_restart=a.kill_on_restart, supplier_down_s=a.supplier_down, resume=a.resume,
                    upgrade=a.upgrade)
        out = r["output"] or {}
        print(json.dumps({"run": run, "status": r["status"], "seconds": r["seconds"], "instances": r["instances"],
                          "resumed_at": out.get("resumed_at"), "asked": out.get("asked_lines"),
                          "orders": len(r["orders"]), "failure": r["failure"],
                          "foreign_workers": r.get("foreign_workers")}), flush=True)
        if r["status"] != "COMPLETED" or r.get("foreign_workers") or r.get("stale_instances") or r.get("stand_in_answers"):
            bad.append(run)
    if bad:   # a long batch watches this exit code: a run that did not finish is a problem to look at
        sys.exit(f"did not finish cleanly: {', '.join(bad)}")


if __name__ == "__main__":
    main()
