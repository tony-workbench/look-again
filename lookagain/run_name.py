"""Which names a run may have, and which folders under runs/ are a run's: one check for everything that takes a
run's name from outside, so no command reads, empties or deletes a folder that is something else."""

from __future__ import annotations

import argparse
import re
from pathlib import Path

from . import config

SHAPE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,80}")
# Folders in runs/ that belong to the services, the checks and the scripts.
TAKEN = frozenset(
    "catalyst-archive catalyst-outbox components etcd exam-cases graph locks logs model-tokens paid pids releases secrets "
    "stop verify".split()
)
RECORD = ("result.json", "trace.jsonl", "live-*")  # what a run writes; live-* is there before anything else


class BadRunName(ValueError):
    """Not a run's name, or the name of something else in runs/. The message says which."""


def checked(name: str) -> str:
    """The name, when a run may have it."""
    if not SHAPE.fullmatch(name):
        raise BadRunName(
            "a run name has letters, digits, dots, dashes and underscores, and starts with one of the first two"
        )
    if name.lower() in TAKEN:  # also on a disk that does not tell capitals apart
        raise BadRunName(f"runs/{name} is not a run: another part of the program keeps its files there")
    return name


def argument(name: str) -> str:
    """The same check for a command line."""
    try:
        return checked(name)
    except BadRunName as e:
        raise argparse.ArgumentTypeError(str(e)) from None


def finished(name: str) -> str:
    """For a command line: the name of a run that ended."""
    if not (config.RUNS / argument(name) / "result.json").is_file():
        raise argparse.ArgumentTypeError(f"no finished run called {name!r}")
    return name


def folder(name: str) -> Path:
    """The run's folder, there or not, once its files may be deleted: it is empty or holds a run's record."""
    d = config.RUNS / checked(name)
    if d.is_symlink() or (d.exists() and not d.is_dir()):
        raise BadRunName(f"{d.name} in {config.RUNS.name}/ is not a folder of its own; nothing was deleted")
    if d.is_dir() and any(d.iterdir()) and not any(True for r in RECORD for _ in d.glob(r)):
        raise BadRunName(f"{d.name} in {config.RUNS.name}/ holds no run's record; nothing was deleted")
    return d
