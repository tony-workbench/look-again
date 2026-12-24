"""One hash for the code of a run: lookagain/ and policy/ as they lie on the disk, uncommitted changes included.

A result keeps it, so it can be told later whether the result was made by the code that is here (verify.sh,
case same-code), also when the commit it names was replaced.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def code_sha256(root: Path = ROOT) -> str:
    files = sorted([*(root / "lookagain").glob("*.py"), *(f for f in (root / "policy").rglob("*") if f.is_file())])
    lines = [f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {f.relative_to(root)}\n" for f in files]
    return hashlib.sha256("".join(lines).encode()).hexdigest()
