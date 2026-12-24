"""Start, check and stop the local services: Relate, Redis, Dapr and the simulated supplier.

  scripts/stack.sh up        start what is not running yet; every service must answer a real question
  scripts/stack.sh status    what runs, on which port, and whether it answers
  scripts/stack.sh down      stop what `up` started and check that the ports are closed; the data stays
  scripts/stack.sh restart-dapr   only the Dapr sidecar; runs that wait are kept and carry on
  scripts/stack.sh doctor    what this machine has and lacks; starts and installs nothing
  scripts/stack.sh seed      put one example order's parts list in Relate, for looking around
  scripts/stack.sh reset     stop, then delete the graph and the workflow state (asks for --yes)

LA_TARGET=catalyst starts Relate and the supplier only: Diagrid Catalyst runs the workflow engine.
LA_PORT_OFFSET=100 moves every port, so a second checkout can run beside the first; `up` then writes
runs/ports.sh, which points the other commands at those ports. Each service's process is noted in
runs/pids/, and only processes noted there are ever stopped.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lookagain import settings  # noqa: E402
from scripts import pins, stack_services  # noqa: E402
from scripts.stack_services import Service, StackError  # noqa: E402

SEED_PO = "PO-EXAMPLE"
STOP_WAIT_S = 15.0


@dataclass(frozen=True)
class Started:
    """One service this checkout started. The start time tells it from a later process with the same id."""

    name: str
    pid: int
    since: str
    ports: tuple[int, ...]
    commit: str | None
    log: str


def runs_dir() -> Path:
    from lookagain import config

    return config.RUNS


def _pids() -> Path:
    folder = runs_dir() / "pids"
    folder.mkdir(parents=True, exist_ok=True)
    folder.chmod(0o700)
    return folder


@contextmanager
def only_one() -> Iterator[None]:
    """Two stack commands at once would start everything twice."""
    with (_pids() / ".lock").open("w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise StackError("another scripts/stack.sh command is running in this checkout") from None
        yield


# --- processes ------------------------------------------------------------------------------------------


def _ps(pid: int, what: str) -> str:
    r = subprocess.run(["ps", "-o", f"{what}=", "-p", str(pid)], capture_output=True, text=True, timeout=10)
    return " ".join(r.stdout.split())


def started_at(pid: int) -> str:
    """When the process started; empty when there is none, or it has ended and only waits to be collected."""
    return "" if _ps(pid, "stat").startswith("Z") else _ps(pid, "lstart")


def is_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def holder(port: int) -> tuple[int, str] | None:
    """The process listening on a port, when lsof is there to say."""
    if not shutil.which("lsof"):
        return None
    out = subprocess.run(
        ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-Fpc"], capture_output=True, text=True, timeout=20
    ).stdout.splitlines()
    got = {line[0]: line[1:] for line in reversed(out) if line}
    return (int(got["p"]), got.get("c", "?")) if "p" in got else None


def read(name: str) -> Started | None:
    f = _pids() / f"{name}.json"
    if not f.exists():
        return None
    try:
        d = json.loads(f.read_text())
        return Started(d["name"], int(d["pid"]), d["since"], tuple(d["ports"]), d["commit"], d["log"])
    except (ValueError, KeyError, TypeError):  # cut while writing: nothing to trust in it
        return None


def alive(s: Started | None) -> bool:
    return s is not None and bool(s.since) and started_at(s.pid) == s.since


def commit() -> str | None:
    from lookagain.version import code_version

    found = code_version()["commit"]
    return found if isinstance(found, str) else None


def _is_ours(s: Started, port: int) -> bool:
    """The listener belongs to the process group `up` started (Catalyst's supplier is a child of the CLI)."""
    held = holder(port)
    return held is None or held[0] == s.pid or _ps(held[0], "pgid") == str(s.pid)


def answer(service: Service, s: Started | None) -> str:
    """'' when the service is ours and gives the right answer, else what is wrong."""
    if s is None or not alive(s):
        return "is not running"
    for port in service.ports:
        if not is_open(port):
            return f"has not opened port {port}"
        if not _is_ours(s, port):
            return f"does not hold port {port}; another process does"
    try:
        service.ask()
    except Exception as e:  # any wrong answer means the same here: not ready
        return f"does not answer correctly yet ({type(e).__name__})"
    return ""


def _clean_env(extra: dict[str, str], keep_settings: bool) -> dict[str, str]:
    """No key or token reaches a program that does not need it; third-party programs get no settings at all."""
    env = settings.for_child(**extra)
    for name, s in settings.SETTINGS.items():
        if name in env and name not in extra and (s.secret or not keep_settings):
            del env[name]
    local = "127.0.0.1,localhost"
    return env | {"NO_PROXY": local, "no_proxy": local, "RELATE_TELEMETRY": "off", "DO_NOT_TRACK": "1"}


# --- up and down ----------------------------------------------------------------------------------------


def start(service: Service) -> Started:
    for port in service.ports:
        if is_open(port):
            who = holder(port)
            named = f"{who[1]} (process {who[0]})" if who else "another process"
            raise StackError(
                f"port {port} for {service.name} is held by {named}, which this command did not start. "
                "Stop it yourself, or use other ports: LA_PORT_OFFSET=100 scripts/stack.sh up"
            )
    logs = runs_dir() / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    log = logs / f"{service.name}.log"
    ours = service.name == "supplier"
    try:
        with log.open("ab") as out:
            p = subprocess.Popen(
                service.argv,
                cwd=ROOT,
                env=_clean_env(service.env, keep_settings=ours),
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
    except FileNotFoundError:
        raise StackError(f"{service.name} needs {service.argv[0]}, which is not installed; see LOCAL_DEV.md") from None
    s = Started(service.name, p.pid, started_at(p.pid), service.ports, commit(), str(log))
    part = _pids() / f"{service.name}.part"
    part.write_text(json.dumps(asdict(s)))
    part.replace(_pids() / f"{service.name}.json")
    end, wrong = time.monotonic() + service.wait_s, "did not start"
    while time.monotonic() < end:
        if p.poll() is not None:
            wrong = f"ended with code {p.returncode}"
            break
        if not (wrong := answer(service, s)):
            return s
        time.sleep(0.25)
    stop(s)
    raise StackError(f"{service.name} {wrong}; see {log}")


def stop(s: Started) -> None:
    """Ask the process to end, wait, then force it. Only a process noted by `start` gets here."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        if not alive(s):
            break
        try:
            os.killpg(s.pid, sig)
        except ProcessLookupError:
            break
        end = time.monotonic() + STOP_WAIT_S
        while alive(s) and time.monotonic() < end:
            try:  # collect it when it is our own child
                os.waitpid(s.pid, os.WNOHANG)
            except ChildProcessError:
                pass
            time.sleep(0.1)
    (_pids() / f"{s.name}.json").unlink(missing_ok=True)


def services(target: str) -> list[Service]:
    from lookagain import config

    p, runs = stack_services.ports(), runs_dir()
    auth = Path(settings.find("LA_RELATE_AUTH_FILE") or config.secret_file("relate.auth"))
    out = stack_services.relate_pair(p, runs / "graph", auth)
    if target == "local":
        out += stack_services.dapr(p, runs)
    return [*out, stack_services.supplier(p, target)]


def _write_env() -> Path:
    f = runs_dir() / "ports.sh"
    lines = [f"export {k}={v}" for k, v in stack_services.exports(stack_services.ports()).items()]
    if settings.find("LA_RUNS_DIR"):
        lines.append(f"export LA_RUNS_DIR='{runs_dir()}'")
    f.write_text(
        "# Written by scripts/stack.sh up: points the other commands at this stack.\n" + "\n".join(lines) + "\n"
    )
    return f


def up() -> int:
    target = settings.text("LA_TARGET")
    stack_services.check_local(target)
    with only_one():
        begun: list[Started] = []
        try:
            for service in services(target):
                before = read(service.name)
                if before and not answer(service, before) and (service.name != "supplier" or before.commit == commit()):
                    print(f"{service.name}: already running")
                    continue
                if before:  # this checkout's earlier process: hung, half started or on older code
                    stop(before)
                begun.append(start(service))
                print(f"{service.name}: up on port {', '.join(map(str, service.ports))}")
        except BaseException:
            for s in reversed(begun):  # leave nothing half started
                stop(s)
            raise
        env = _write_env()
    print(f"Ready ({target}): every service is on 127.0.0.1 and answered. Stop it with: scripts/stack.sh down")
    if settings.whole("LA_PORT_OFFSET"):
        print(f"Other ports are in use: run `. {env}` before any other command in this shell.")
    return 0


def _noted() -> list[Started]:
    """What `up` started, the newest first."""
    files = sorted(_pids().glob("*.json"), key=lambda f: f.stat().st_mtime, reverse=True)
    return [s for f in files if (s := read(f.stem))]


def down() -> int:
    left = 0
    with only_one():
        noted = _noted()
        for s in noted:
            stop(s)
            still = [p for p in s.ports if is_open(p)]
            left += len(still)
            closed = "ports closed" if not still else f"port {still} is still open, held by another process"
            print(f"{s.name}: stopped, {closed}")
        for f in _pids().glob("*.json"):  # a note that could not be read
            f.unlink()
    if not noted:
        print("nothing to stop: this checkout started no service")
    return 1 if left else 0


def restart_dapr() -> int:
    """For a sidecar that answers but gives its workers no work (target.lists_a_worker). The runs are in Redis."""
    with only_one():
        if noted := read("daprd"):
            stop(noted)
    return up()


def status() -> int:
    bad = 0
    for service in services(settings.text("LA_TARGET")):
        s = read(service.name)
        wrong = answer(service, s)
        bad += bool(wrong)
        old = " (older code: run scripts/stack.sh up)" if s and not wrong and s.commit != commit() else ""
        ports = ", ".join(map(str, service.ports))
        print(f"{service.name:10} port {ports:12} " + (wrong or f"ok, process {s.pid if s else '?'}{old}"))
    return 1 if bad else 0


def reset(yes: bool) -> int:
    doomed = [d for d in (runs_dir() / "graph", runs_dir() / "etcd") if d.exists()]
    print("reset deletes every order, approval and answer in Relate and all workflow state on this machine:")
    for d in doomed:
        print(f"  {d}")
    print("The recorded runs, the supplier's order book and the logins stay.")
    if not yes:
        print("Nothing was deleted. To go on: scripts/stack.sh reset --yes")
        return 1
    if down():
        return 1
    for d in doomed:
        shutil.rmtree(d)
    print("deleted; start again with scripts/stack.sh up")
    return 0


def seed() -> int:
    for k, v in stack_services.exports(stack_services.ports()).items():
        settings.put(k, v)  # before config reads them
    from lookagain import graph
    from lookagain.bom import BOM
    from lookagain.records import RunId

    graph.setup()
    graph.wipe_po(SEED_PO)
    graph.save_bom(SEED_PO, RunId("example"), "look_again", [line.to_dict() for line in BOM])
    print(f"{SEED_PO}: {len(graph.quantities(SEED_PO))} lines in Relate")
    return 0


def main() -> int:
    commands = {"up": up, "down": down, "restart-dapr": restart_dapr, "status": status, "seed": seed}
    ap = argparse.ArgumentParser(
        prog="scripts/stack.sh", description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    ap.add_argument("command", nargs="?", default="up", choices=[*commands, "doctor", "reset"])
    ap.add_argument("--yes", action="store_true", help="reset only: really delete")
    a = ap.parse_args()
    if a.command == "doctor":
        from scripts import doctor

        return doctor.main()
    if a.command == "reset":
        return reset(a.yes)
    return commands[a.command]()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (StackError, pins.PinError, settings.SettingError) as e:
        raise SystemExit(f"stack: {e}") from None
