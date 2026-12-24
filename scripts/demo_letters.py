"""The three supplier letters of the demo, word for word from a blind exam set, with what Look Again did with each.

    python scripts/demo_letters.py     # writes demo/data/letters.json; needs no service and no key

The letters are test letters: they were written for the exam, no supplier sent them. The price is the recorded answer
of the reader in that set. Whether a person is asked comes from the same code that decides it in a run, given the
recorded answers.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lookagain.open_answers import doubt, left_open  # noqa: E402

SET = ROOT / "exams" / "blind-22"
MODEL = "claude-sonnet-5-6"
SHOWN = ("b22-ack-098", "b22-ack-129", "b22-ack-106")
OUT = ROOT / "demo" / "data" / "letters.json"


def _answers(kind: str) -> dict:
    return json.loads((SET / f"{kind}-{MODEL}.json").read_text())["answers"]


def letters() -> dict:
    cases = {c["id"]: c for c in map(json.loads, filter(str.strip, (SET / "acks.jsonl").read_text().splitlines()))}
    read, points = _answers("answers"), _answers("points")
    rows = []
    for name in SHOWN:
        case, price = cases[name], read[name]["unit_price"]
        note, qty = case["note"], case["qty"]
        found = doubt(note, price, qty)
        sure = price is None or (found is not None and found.sure)
        why = found.why if found and sure else left_open(note, points[name], price, qty) if not sure else "no one price"
        rows.append({"line": case["line"], "qty": qty, "note": note, "price": price, "asks": why is not None})
    return {"set": SET.name, "letters": rows}


if __name__ == "__main__":
    OUT.write_text(json.dumps(letters(), separators=(",", ":")) + "\n")
    print(OUT.relative_to(ROOT))
