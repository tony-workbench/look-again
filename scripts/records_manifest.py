"""What is in records/*.tar.gz: python scripts/records_manifest.py [--write]

tests/records-manifest.json says for each archive its SHA-256, its runs, when they ran, on which engine and
model, by which commit, and which parts were real and which simulated. All of it but the last is read from the
archive itself. Without --write this compares the file with the archives and fails when they differ;
scripts/pack_records.py writes it again after packing.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lookagain.log import utc_now  # noqa: E402

MANIFEST = ROOT / "tests" / "records-manifest.json"
NOT_RECORDED = "not recorded"
REAL = ["the workflow engine", "Relate", "Rulegate", "the model's answers", "the worker kills (SIGKILL)"]
SIMULATED = [
    "the supplier: its offers, faults, orders and deliveries",
    "the manager and the director, who answer by a fixed rule",
    "the clock: waits are shorter by time_scale, a person's by human_scale",
]


def _one_or_all(values: set[str]) -> str | list[str]:
    known = sorted(values)
    return known[0] if len(known) == 1 else known


def _models(trace: str) -> set[str]:
    rows = [json.loads(x) for x in trace.splitlines() if '"kind": "model"' in x and x.endswith("}")]
    return {f"{r.get('model')} through {r.get('provider')}" for r in rows}


def describe(archive: Path) -> dict:
    results, models = [], set()
    with tarfile.open(archive) as tar:
        for member in tar:
            name = Path(member.name).name
            if name not in ("result.json", "trace.jsonl") or (held := tar.extractfile(member)) is None:
                continue
            text = held.read().decode()
            if name == "result.json":
                results.append(json.loads(text))
            else:
                models |= _models(text)
    times = [e["ts"] for r in results for e in r["events"]]
    return {
        "file": str(archive.relative_to(ROOT)) if archive.is_relative_to(ROOT) else archive.name,
        "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
        "runs": len(results),
        "first_event": utc_now(min(times)),
        "last_event": utc_now(max(times)),
        "commit": _one_or_all({r.get("commit") or NOT_RECORDED for r in results}),
        "computer": _one_or_all({(r.get("machine") or {}).get("os") or NOT_RECORDED for r in results}),
        "engine": _one_or_all({(r.get("engine") or {}).get("target") or NOT_RECORDED for r in results}),
        "model": _one_or_all(models),
        "time_scale": _one_or_all({str(r.get("time_scale")) for r in results}),
        "human_scale": _one_or_all({str(r.get("human_scale")) for r in results}),
        "real": REAL,
        "simulated": SIMULATED,
    }


def described(folder: Path) -> list[dict]:
    return [describe(a) for a in sorted(folder.glob("*.tar.gz"))]


def problems(folder: Path = ROOT / "records", manifest: Path = MANIFEST) -> list[str]:
    said = {x["file"]: x for x in json.loads(manifest.read_text())["archives"]}
    found = {x["file"]: x for x in described(folder)}
    out = [f"{f}: in the manifest, not in the folder" for f in sorted(said.keys() - found.keys())]
    out += [f"{f}: not in the manifest" for f in sorted(found.keys() - said.keys())]
    for f in sorted(found.keys() & said.keys()):
        out += [
            f"{f}: {k} is {v}, the manifest says {said[f].get(k)}" for k, v in found[f].items() if said[f].get(k) != v
        ]
    return out


def write(folder: Path = ROOT / "records", manifest: Path = MANIFEST) -> None:
    manifest.write_text(json.dumps({"archives": described(folder)}, indent=2) + "\n")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--write", action="store_true", help="write the file again from the archives")
    if ap.parse_args().write:
        write()
    wrong = problems()
    for w in wrong:
        print(f"WRONG  {w}")
    return 1 if wrong else 0


if __name__ == "__main__":
    raise SystemExit(main())
