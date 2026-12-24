"""What this machine has and lacks for each way of running the repository. Reads only: starts and installs nothing."""

from __future__ import annotations

import importlib.util
import shutil
import stat
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lookagain import settings  # noqa: E402
from scripts import pins, stack_services  # noqa: E402

PACKAGES = ("dapr", "fastapi", "uvicorn", "httpx", "neo4j", "crewai", "rulegate", "relate", "pytest")


@dataclass(frozen=True)
class Line:
    needed: str  # "all": every command; "local": a new run here; "extra": one optional command
    what: str
    ok: bool
    says: str


def _version(*argv: str) -> str:
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return ""
    return (r.stdout or r.stderr).strip().splitlines()[0] if (r.stdout or r.stderr).strip() else ""


def python() -> Iterator[Line]:
    v = sys.version_info
    yield Line("all", "Python", (3, 11) <= v[:2] <= (3, 13), f"{v.major}.{v.minor}.{v.micro} (needs 3.11 to 3.13)")
    lacking = [m for m in PACKAGES if importlib.util.find_spec(m) is None]
    yield Line(
        "all",
        "packages",
        not lacking,
        f"missing: {', '.join(lacking)}; pip install -r requirements.txt" if lacking else "all there",
    )


def programs() -> Iterator[Line]:
    for name in ("relate", *pins.DAPR):
        f = pins.look(name)
        yield Line("local", name, f.state == "ok", f.says)
    redis = _version("redis-server", "--version")
    yield Line(
        "local",
        "redis-server",
        bool(redis),
        redis[:40] or "not installed; brew install redis, or apt install redis-server",
    )
    for name, why in (
        ("node", "the pages' checks"),
        ("ffmpeg", "the video and its length test"),
        ("docker", "a self-hosted Nasiko"),
        ("diagrid", "runs on Diagrid Catalyst"),
        ("lsof", "naming the process that holds a port"),
    ):
        there = shutil.which(name) is not None
        yield Line("extra", name, there, "there" if there else f"not installed; only for {why}")


def _private(path: Path, mode: int, how: str) -> Line:
    if not path.exists():
        return Line("all", path.name, True, "not there, so nothing to protect")
    got = stat.S_IMODE(path.stat().st_mode)
    return Line(
        "all",
        path.name,
        got & ~mode == 0,
        f"mode {got:o}" + ("" if got & ~mode == 0 else f", others can read it; {how}"),
    )


def private_files() -> Iterator[Line]:
    yield _private(ROOT / ".env", 0o600, "chmod 600 .env")
    folder = ROOT / "runs" / "secrets"
    yield _private(folder, 0o700, "chmod 700 runs/secrets")
    for f in sorted(folder.glob("*")) if folder.is_dir() else []:
        yield _private(f, 0o600, f"chmod 600 runs/secrets/{f.name}")


def addresses() -> Iterator[Line]:
    from scripts.stack import holder, is_open  # stack.py starts this file, so it is read late

    target = settings.text("LA_TARGET")
    try:
        stack_services.check_local(target)
        ports = stack_services.ports()
    except stack_services.StackError as e:
        yield Line("local", "addresses", False, str(e))
        return
    yield Line("local", "addresses", True, "all on this machine")
    for name in (
        "bolt",
        "http",
        "mcp",
        "supplier",
        *(("redis", "placement", "scheduler", "dapr_grpc") if target == "local" else ()),
    ):
        if is_open(ports[name]):
            who = holder(ports[name])
            by = f"{who[1]} (process {who[0]})" if who else "some process"
            yield Line(
                "extra",
                f"port {ports[name]}",
                True,
                f"in use by {by}; scripts/stack.sh status says if it is this checkout's",
            )


def lines() -> list[Line]:
    return [*python(), *programs(), *private_files(), *addresses()]


def main() -> int:
    found = lines()
    for x in found:
        print(f"{'ok  ' if x.ok else 'LACK' if x.needed != 'extra' else 'none'}  {x.what:14} {x.says}")
    lacking = [x for x in found if not x.ok]
    basic = not any(x.needed == "all" for x in lacking)
    local = basic and not any(x.needed == "local" for x in lacking)
    print(
        f"\nCheck the recorded runs: {'ready' if basic else 'not ready'}. A new run on this machine: {'ready' if local else 'not ready'}."
    )
    if not local:
        print("scripts/setup.sh goes through what is missing, one step at a time.")
    return 0 if local else 1


if __name__ == "__main__":
    raise SystemExit(main())
