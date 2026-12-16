"""Pack the records of the break_it and recovery-1 runs, so they can be checked without this machine.

  python scripts/pack_records.py            # writes records/break_it-runs.tar.gz and records/recovery-1-runs.tar.gz
  tar xzf records/recovery-1-runs.tar.gz    # unpacks into runs/rec-r1-*/
  python -m lookagain.replay rec-r1-01 --nasiko-saved   # the replay check, and the trace against Nasiko's span list

For each run: its trace, result, Catalyst's record, the span list Nasiko holds for it
(nasiko-spans.json, from `python -m lookagain.nasiko spans <run>`), its Rulegate store, and the
supplier's own rows for that run (orders and deliveries from the supplier's order book, as
supplier.json). Only runs that ended (they have a result.json); the leftovers of the cuts that
exams/README.md describes did not end, so they are not packed.
"""
import io
import json
import sqlite3
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNS = ROOT / "runs"
FILES = ("trace.jsonl", "result.json", "catalyst.json", "catalyst-children.json", "nasiko.json", "nasiko-spans.json",
         "crewai.jsonl")


def _rows(db: sqlite3.Connection, sql: str, *args) -> list[dict]:
    cur = db.execute(sql, args)
    names = [c[0] for c in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


def supplier(db: sqlite3.Connection, world: str) -> dict:
    return {"source": "the supplier's order book (runs/distributor.db), the rows of this run's world",
            "world": world,
            "orders": _rows(db, "SELECT * FROM orders WHERE world=? ORDER BY id", world),
            "delivery": _rows(db, "SELECT d.* FROM delivery d JOIN orders o ON o.id=d.order_id WHERE o.world=? ORDER BY d.order_id", world)}


def pack(pattern: str, out: Path, db: sqlite3.Connection) -> int:
    dirs = sorted(d for d in RUNS.glob(pattern) if (d / "result.json").exists())
    out.parent.mkdir(exist_ok=True)
    with tarfile.open(out, "w:gz") as tar:
        for d in dirs:
            for f in FILES:
                if (d / f).exists():
                    tar.add(d / f, arcname=f"runs/{d.name}/{f}")
            if (d / "rules").is_dir():
                tar.add(d / "rules", arcname=f"runs/{d.name}/rules")
            world = json.loads((d / "result.json").read_text()).get("world")
            if world:
                data = json.dumps(supplier(db, world), indent=1, default=str).encode()
                info = tarfile.TarInfo(f"runs/{d.name}/supplier.json")
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
    return len(dirs)


def main() -> None:
    db = sqlite3.connect(f"file:{RUNS / 'distributor.db'}?mode=ro", uri=True)
    for pattern, name in (("break-*", "break_it-runs"), ("rec-r1-*", "recovery-1-runs")):
        n = pack(pattern, ROOT / "records" / f"{name}.tar.gz", db)
        print(name, n, "runs", round((ROOT / "records" / f"{name}.tar.gz").stat().st_size / 1e6, 1), "MB", file=sys.stderr)


if __name__ == "__main__":
    main()
