"""One attempt at a run, watched from outside: the faults it was asked for, applied when their moment comes,
and everything that happened noted in `events`. harness.run_one makes one of these per run."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import grpc
import httpx

from . import config, graph, safety, settings
from .bom import BY_LINE, CRASH_LINE, PRICE_LINE, SHORT_LINE
from .harness_options import Options
from .harness_people import Manager
from .log import error_code

if TYPE_CHECKING:
    from dapr.ext.workflow import DaprWorkflowClient

    from .harness import Worker

KILL_POINT = f"after_send:{CRASH_LINE}"
ENDED = ("COMPLETED", "FAILED", "TERMINATED")

# A breaker that trips in a run no test planned it for is looked at by the person on duty, who presses
# Resume after this many seconds; a run held longer than HELD_LIMIT_S in all ends as not finished.
OPERATOR_RESUME_S = settings.number("LA_OPERATOR_RESUME_S")
HELD_LIMIT_S = settings.number("LA_HELD_LIMIT_S")
GIVEN_UP = "given-up"  # this file in the run's folder says so
LOOK_EVERY_S = 0.2
STATUS_TRIES = 5
STOP_HOLD_S = 6  # a planned Stop is on this long unless the case says otherwise
RESUME_AGAIN_S = 15  # still suspended this long after Resume: press it again
LIVE_DOWN_S = 4  # a live run's worker stays off a few seconds, as a reboot would
NEW_BOOT_WAIT_S = 60  # for the new worker's first record, before it is killed again
ANSWER_WAIT_S = 30  # for the manager's answer while the worker is down
EXPIRY_WAIT_S = 1800  # the longest a run waits for its approvals to run out by the clock


def story_changes(world: str) -> dict:
    """What changes in the world while the worker is down (the EB-1 story: battery packs run short, tires rise 4 %)."""
    short, price = BY_LINE[SHORT_LINE], BY_LINE[PRICE_LINE]
    return {
        "world": world,
        "changes": [
            {"dist": "dk", "mpn": short.mpn, "set": {"stock": 120, "lead_weeks": 52}},
            {"dist": "dk", "mpn": price.mpn, "set": {"unit_price": round(price.approved_price * 1.04, 6)}},
        ],
        "cfg": {"late_acks": [118, 119, 120, 121, 122], "dup_acks": [121], "unlined_acks": [117]},
    }


def _read_state(client: DaprWorkflowClient, instance: str, *, fetch_payloads: bool) -> Any:  # noqa: ANN401  the SDK's own state object
    """Retry a dropped status read without rescheduling the workflow or its writes."""
    for attempt in range(STATUS_TRIES):
        try:
            return client.get_workflow_state(instance, fetch_payloads=fetch_payloads)
        except grpc.RpcError as exc:
            code = getattr(exc, "code", lambda: None)()
            if code != grpc.StatusCode.UNAVAILABLE or attempt == STATUS_TRIES - 1:
                raise
            time.sleep(2**attempt)
    return None


def _stop_due(stop: dict, po: str, events: list, run: str) -> bool:
    """Whether the planned Stop should be pressed now."""
    at = stop["at"]
    if at == "restart":
        return any(e["what"] == "restart" for e in events)
    if at.startswith("ask:"):
        line = int(at.split(":")[1])
        return any(a["event"] == "decision" and line in a["lines"] for a in graph.asks_open(po))
    if at == "breaker":
        st = safety.state() or {}  # this run's own breaker, never another batch's
        return st.get("run") == run and st.get("source", "").startswith("breaker:")
    raise ValueError(f"unknown stop point {at}")


def supplier_config(opt: Options) -> dict:
    """The world's settings at the supplier. order:150 hangs once past the client timeout, order:150*3 three
    times; lose:order:140*3 makes three order requests for line 140 time out and never land."""
    cfg: dict = {}
    for spec in opt.hang or []:
        what, key = ("lose", spec[5:]) if spec.startswith("lose:") else ("hang", spec)
        cfg.setdefault(what, {})[key.split("*")[0]] = int(key.split("*")[1]) if "*" in key else 1
    if opt.ack_up:
        cfg["ack_up"] = {str(k): v for k, v in opt.ack_up.items()}
    cfg["slips"] = {str(k): v for k, v in (config.SLIPS if opt.slips is None else opt.slips).items()}
    return cfg


@dataclass
class Attempt:
    run: str
    mode: str
    opt: Options
    iid: str
    client: DaprWorkflowClient
    worker: Worker
    manager: Manager
    inp: dict
    boots: list[str]
    events: list[dict] = field(default_factory=list)
    instances: list[str] = field(default_factory=list)
    t0: float = 0.0
    crashed: bool = False
    paused: bool = False
    handed: bool = False
    stalled: bool = False
    held: float = 0.0  # time under Stop counts toward neither the timeout nor a stall
    last_stop: float = 0.0
    suspended_since: float = 0.0  # since when the instance has been suspended with no Stop on
    pressed: float | None = None  # when the planned Stop was pressed; -1 once resumed

    @property
    def po(self) -> str:
        return self.inp["po"]

    @property
    def folder(self) -> Path:
        return config.RUNS / self.run

    @property
    def many(self) -> bool:
        """Restart after every crash, not only the first."""
        return self.opt.live is not None or self.opt.kill_on_restart or len(self.inp["kills"]) > 1

    def note(self, what: str, **facts: object) -> None:
        self.events.append({"ts": time.time(), "what": what, **facts})

    def start(self) -> None:
        self.instances.append(self.iid)
        self.client.schedule_new_workflow("purchase_run", input=self.inp, instance_id=self.iid)
        self.t0 = time.time()
        if self.opt.live is not None:
            self.opt.live.update(
                instance=self.iid, events=self.events, boots=self.boots, t0=self.t0, worker=self.worker
            )

    def watch(self) -> str:
        """Until the run ends, stalls or is held for good. Returns how it ended."""
        self.start()
        tick, status = time.time(), "UNKNOWN"
        while True:
            self.planned_stop()
            self.operator_resume()
            if safety.state():
                self.held += time.time() - tick
                self.last_stop = time.time()
                if self.held > HELD_LIMIT_S:
                    self.held_too_long()
                    break
            tick = time.time()
            if time.time() - self.t0 - self.held > self.opt.timeout:
                raise TimeoutError(f"{self.run} did not finish in {self.opt.timeout}s")
            st = _read_state(self.client, self.instances[-1], fetch_payloads=False)
            status = st.runtime_status.name if st else "UNKNOWN"
            if status in ENDED:
                break
            self.resume_again(status)
            if self.nothing_moves():
                break
            self.crash_now()
            self.after_a_crash()
            self.kill_while_asking()
            self.pause_instead()
            time.sleep(LOOK_EVERY_S)
        if not self.stalled:
            self.note("finished", status=status)
        self.manager.stop.set()
        if self.pressed and self.pressed > 0 and (safety.state() or {}).get("run") == self.run:
            safety.resume()  # ended while held by its own Stop
            self.note("resumed", at_end=True)
        return "STALLED" if self.stalled else status

    # --- Stop ---
    def planned_stop(self) -> None:
        stop = self.opt.stop
        if not stop:
            return
        if self.pressed is None and self.crashed and _stop_due(stop, self.po, self.events, self.run):
            self.pressed = time.time()
            if stop["at"] != "breaker":
                safety.stop("test", f"Stop pressed at {stop['at']}", self.run)
            self.note("stop_pressed", at=stop["at"], by=(safety.state() or {}).get("source"))
            if stop.get("kill"):  # the worker dies while everything is held
                time.sleep(1.0)
                self.kill("while_stopped")
                self.restart()
        if self.pressed and self.pressed > 0 and time.time() - self.pressed >= stop.get("hold_s", STOP_HOLD_S):
            f = self.folder / "paused.json"
            ids = json.loads(f.read_text()).get("instances", []) if f.exists() else []
            if (safety.state() or {}).get("run") == self.run:  # only this run's own Stop is released
                safety.resume()
            self.note("resumed", dapr_paused=ids)
            self.pressed = -1.0

    def operator_resume(self) -> None:
        """A breaker tripped that no test planned: the person on duty looks, and presses Resume."""
        now = safety.state() or {}
        mine = now.get("run") == self.run and now.get("source", "").startswith("breaker:")
        if not self.opt.stop and mine and time.time() - now.get("at", time.time()) >= OPERATOR_RESUME_S:
            safety.resume()
            self.note("resumed_by_operator", after=now.get("source"), why=now.get("reason"))

    def held_too_long(self) -> None:
        """Held for good: the run ends here, not finished, instead of waiting forever."""
        self.note("held_too_long", held_s=round(self.held))
        (self.folder / GIVEN_UP).touch()
        for i in reversed(self.instances):
            try:
                self.client.terminate_workflow(i)
            except Exception as e:  # noqa: BLE001  already ended
                self.note("terminate_note", error=error_code(e))
        if (safety.state() or {}).get("run") == self.run:  # this run's own Stop: the next run starts free
            safety.resume()

    def resume_again(self, status: str) -> None:
        """Resume was pressed but the engine kept the instance suspended: press it again."""
        if status != "SUSPENDED" or safety.state():
            self.suspended_since = 0.0
            return
        self.suspended_since = self.suspended_since or time.time()
        if time.time() - self.suspended_since > RESUME_AGAIN_S:
            self.note("resumed_again", instances=safety.resume_instances(self.run))
            self.suspended_since = 0.0

    def nothing_moves(self) -> bool:
        """Nothing happened for a long time: say so, do not hang."""
        tr = self.folder / "trace.jsonl"
        moved = [tr.stat().st_mtime if tr.exists() else self.t0, self.last_stop, *(e["ts"] for e in self.events)]
        quiet = time.time() - max(moved)
        if quiet > config.STALL_S:
            self.stalled = True
            self.note("stalled", quiet_s=round(quiet, 1))
        return self.stalled

    # --- crashes ---
    def kill(self, point: str) -> None:
        p = self.worker.process
        p.kill()
        p.wait()
        self.note("crash", point=point, exit=p.returncode)

    def restart(self) -> None:
        self.boots.append(self.worker.start())
        self.note("restart", boot=self.boots[-1], instance=self.instances[-1])

    def crash_now(self) -> None:
        """The presenter pulled the plug."""
        if self.opt.live is not None and self.opt.live.get("kill_now"):
            self.opt.live["kill_now"] = False
            self.worker.process.kill()
            self.worker.process.wait()

    def _point(self) -> str:
        """Where the worker died: the newest kill marker it left since the last event."""
        fired = sorted(self.folder.glob("point-*.done"), key=lambda f: f.stat().st_mtime)
        if fired and fired[-1].stat().st_mtime > (self.events[-1]["ts"] if self.crashed else 0):
            return fired[-1].name[6:-5].replace("-", ":", 1)
        return "manual" if self.opt.live is not None else "during_restart"

    def after_a_crash(self) -> None:
        """The worker is dead: change the world, keep it down as long as asked, start it again."""
        if not self.opt.crash or (self.crashed and not self.many) or self.worker.process.poll() is None:
            return
        point, first = self._point(), not self.crashed
        self.crashed = True
        self.note("crash", point=point, exit=self.worker.process.returncode)
        if first:
            self.change_the_world(self.opt.supplier_down_s)
        if self.mode == "scratch":
            self.start_from_scratch()
            self.note("restart", boot=self.boots[-1], instance=self.instances[-1])
            return
        if self.opt.live is not None:
            time.sleep(self.opt.live.get("down_s", LIVE_DOWN_S))
        if first:
            time.sleep(self.opt.down_s)
            self.let_approvals_expire()
        self.boots.append(self.worker.start())
        if self.opt.live is not None:
            self.opt.live["kill_now"] = False  # a press while it was down does not kill the new worker
        if self.opt.kill_on_restart and len(self.boots) == 2:
            self.kill_once_it_works()
        self.note("restart", boot=self.boots[-1], instance=self.instances[-1])

    def change_the_world(self, down_s: float = 0) -> None:
        change = story_changes(self.inp["world"])
        if down_s:
            change["cfg"]["down_until"] = time.time() + down_s
        httpx.post(f"{config.DIST_URL}/admin/change", json=change).raise_for_status()
        self.note("world_changed", simulated=True, **({"supplier_down_s": down_s} if down_s else {}))

    def let_approvals_expire(self) -> None:
        """While the worker is down: rewrite the expiry (quick, marked simulated), or wait for the real one."""
        if self.opt.expire_while_down:
            q = "MATCH (rc:Receipt {po: $po}) SET rc.expires = $t RETURN count(rc) AS n"
            n = graph.run(q, po=self.po, t=time.time() - 1)[0]["n"]
            self.note("approvals_expired", receipts=n, simulated=True)
        if self.opt.expire_by_clock:
            q = "MATCH (rc:Receipt {po: $po}) RETURN count(rc) AS n, max(rc.expires) AS last"
            row = graph.run(q, po=self.po)[0]
            wait = max(0.0, (row["last"] or 0) - time.time() + 1)
            if wait > EXPIRY_WAIT_S:
                raise RuntimeError(
                    f"the approvals run out in {wait:.0f} s: start the worker with a short LA_GRANT_TTL_S"
                )
            time.sleep(wait)
            self.note("approvals_expired", receipts=row["n"], simulated=False, waited_s=round(wait, 1))

    def start_from_scratch(self) -> None:
        """The old run is thrown away and a brand-new run of the same PO starts."""
        (self.folder / f"abandoned-{self.iid}").write_text("old run thrown away")
        self.boots.append(self.worker.start())
        try:
            self.client.terminate_workflow(self.iid)
        except Exception as e:  # noqa: BLE001  it may have ended by itself
            self.note("terminate_note", error=error_code(e))
        new = f"{self.iid}-again"
        (self.folder / f"live-{new}").write_text("started by this attempt")
        self.client.schedule_new_workflow("purchase_run", input={**self.inp, "kills": []}, instance_id=new)
        self.instances.append(new)

    def kill_once_it_works(self) -> None:
        """Crash again once the new worker has started work."""
        tr, t = self.folder / "trace.jsonl", time.time()
        while time.time() - t < NEW_BOOT_WAIT_S and f'"boot": "{self.boots[-1]}"' not in tr.read_text():
            time.sleep(0.05)
        self.worker.process.kill()

    def kill_while_asking(self) -> None:
        """Interrupted handoff: kill the worker while the line's question waits on the manager, keep it down
        until the manager has answered, then restart it."""
        line = self.opt.kill_during_ask
        if not line or not self.crashed or self.handed or self.worker.process.poll() is not None:
            return
        if not any(a["event"] == "decision" and line in a["lines"] for a in graph.asks_open(self.po)):
            return
        self.handed = True
        self.kill(f"waiting_for_manager:{line}")
        since, log = time.time(), self.manager.log

        def answered() -> bool:
            return any(m.get("event") == "decision" and line in m.get("lines", []) for m in log)

        def refused() -> list[dict]:
            return [m for m in log if m["ts"] >= since and "undelivered" in m]

        while time.time() - since < ANSWER_WAIT_S and not answered() and len(refused()) < 2:
            time.sleep(0.05)
        tries = refused()
        self.note(
            "manager_answered_while_down",
            delivered=answered(),
            refused_tries=len(tries),
            refusal=tries[0].get("error", "") if tries else "",
        )
        self.restart()

    def pause_instead(self) -> None:
        """A run without a crash: the world changes at the same point, while the worker waits."""
        done = self.folder / f"point-{KILL_POINT.replace(':', '-')}.done"
        if self.opt.crash or self.paused or not done.exists():
            return
        self.paused = True
        self.note("pause", point=KILL_POINT)
        self.change_the_world()
        (self.folder / "resume.ok").write_text("go")
