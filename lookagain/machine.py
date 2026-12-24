"""What a result was made with: the commit, the computer and how busy it was, the model and its prompt,
and the versions of the services. Every results file carries it, so a number can be tied to one build."""

from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
from functools import lru_cache
from importlib.metadata import PackageNotFoundError, version

import httpx

from . import config, settings, target
from .log import error_code, log, utc_now
from .version import code_version

RESULT_SCHEMA = 2  # result.json; 1 had no commit, times, verdict or machine
TRACE_SCHEMA = 2  # trace.jsonl, said in a run's first record; 1 had no first record like it
RESULTS_SCHEMA = 2  # break_it.json, results.json and scores of new sets
VERSION_TIMEOUT_S = 3
# What a results file does not show, written into it so the numbers are not read as more.
LIMITS = {
    "runs": "The supplier, the approvers and the clock are simulated. One model, one purchase order, one run of each "
    "case, so a rate is not how often this happens in real use.",
    "exam": "The cases are written to be hard and labelled by agents, not by a buyer. One model, asked once a case, "
    "so a score is not how often a mistake happens on real supplier notes.",
    "checker": "The faults are planted in copies of finished runs. This shows that the checker finds these kinds, "
    "not that it finds every fault.",
}


def computer() -> dict:
    """The computer and its load now. `under_load`: more work waiting than there are cores, so times are slow."""
    cores = os.cpu_count() or 1
    load = os.getloadavg()[0] if hasattr(os, "getloadavg") else None
    return {
        "os": f"{platform.system()} {platform.release()} {platform.machine()}",
        "python": platform.python_version(),
        "cpu_count": cores,
        "load_1m": None if load is None else round(load, 2),
        "idle_share": None if load is None else round(max(0.0, 1 - load / cores), 2),
        "under_load": None if load is None else load > cores,
    }


def warn_if_busy() -> bool:
    c = computer()
    if c["under_load"]:
        log("machine_busy", "warning", load_1m=c["load_1m"], cpu_count=c["cpu_count"], note="times will be longer")
    return bool(c["under_load"])


def _package(name: str) -> str | None:
    try:
        return version(name)
    except PackageNotFoundError:
        return None


def _answer(url: str) -> dict:
    r = httpx.get(url, timeout=VERSION_TIMEOUT_S)
    r.raise_for_status()
    got = r.json()
    return got if isinstance(got, dict) else {}


def _dapr() -> str | None:
    if target.endpoint():
        return target.name()  # the hosted engine does not say its version
    return _answer(f"http://127.0.0.1:{settings.text('DAPR_HTTP_PORT')}/v1.0/metadata").get("runtimeVersion")


def _relate() -> str | None:
    exe = shutil.which("relate")
    if not exe:
        return None
    r = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=VERSION_TIMEOUT_S, check=True)
    found = re.search(r"\d+(\.\d+)+", r.stdout)
    return found.group() if found else None


def _nasiko() -> str | None:
    if not settings.find("NASIKO_OTLP_ENDPOINT"):
        return None
    folder = config.ROOT / settings.text("NASIKO_DIR")
    argv = ["git", "-C", str(folder), "rev-parse", "HEAD"]
    r = subprocess.run(argv, capture_output=True, text=True, timeout=VERSION_TIMEOUT_S, check=True)
    return r.stdout.strip()


def services() -> dict[str, str | None]:
    """Versions of what a run uses; None when it is not in use or did not say."""
    out = {"rulegate": _package("rulegate"), "dapr_sdk": _package("dapr")}
    for name, ask in (("dapr", _dapr), ("relate", _relate), ("nasiko", _nasiko)):
        try:
            out[name] = ask()
        except (httpx.HTTPError, OSError, subprocess.SubprocessError, ValueError) as e:
            log("version_unknown", "warning", of=name, code=error_code(e))
            out[name] = None
    return out


@lru_cache(maxsize=1)
def dependencies() -> dict[str, str | None]:
    """The Git tree ids of the folders a result depends on: the same ids mean the same code and rules,
    whatever else a later commit changed."""
    out = {}
    for folder in ("lookagain", "policy"):
        argv = ["git", "-C", str(config.ROOT), "rev-parse", f"HEAD:{folder}"]
        try:
            r = subprocess.run(argv, capture_output=True, text=True, timeout=10, check=True)
            out[folder] = r.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            out[folder] = None
    return out


def prompt() -> dict:
    from . import prompts

    return {"version": prompts.PROMPT_VERSION, "hashes": prompts.prompt_hashes()}


def model_in_use() -> dict:
    from . import claude_program, model

    """The model LA_MODEL names, and the one behind each job, which may be another."""
    via = model.provider()
    return {
        "model": settings.find("LA_MODEL") or model.STAND_IN,
        "model_via": via,
        "model_per_job": model.models(),
        "prompt": prompt(),
        **({"model_program": claude_program.version()} if via == "claude-cli" else {}),
    }


def stamp(started: float | None = None, ended: float | None = None) -> dict:
    """The fields every results file starts with."""
    out = {"schema_version": RESULTS_SCHEMA, **code_version(), "tree": dependencies(), "machine": computer()}
    if started is not None:
        out["started"] = utc_now(started)
    if ended is not None:
        out["ended"] = utc_now(ended)
    return out
