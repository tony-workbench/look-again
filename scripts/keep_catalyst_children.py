"""Save Catalyst's record of every child workflow of a run next to its result, before the
project's workflow store is purged (the free plan holds 64 MB): runs/<run>/catalyst-children.json.

  scripts/catalyst.sh python scripts/keep_catalyst_children.py s0-look_again
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lookagain import config, run_name, target, trace  # noqa: E402


def children(run: str) -> list[str]:
    """The workflow instances in the run's trace that are not the run itself."""
    result = json.loads((config.RUNS / run / "result.json").read_text())
    return sorted(
        {t["instance"] for t in trace.read(run) if t.get("instance") and t["instance"] not in result["instances"]}
    )


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("run", type=run_name.finished)
    run = ap.parse_args().run
    records = {k: target.catalyst_record(k) for k in children(run)}
    (config.RUNS / run / "catalyst-children.json").write_text(json.dumps(records, indent=1, default=str))
    kept = sum(v is not None for v in records.values())
    print(f"{run}: kept Catalyst's record of {kept} of {len(records)} child workflows")
    return 0 if kept == len(records) else 1


if __name__ == "__main__":
    raise SystemExit(main())
