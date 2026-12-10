"""Save Catalyst's record of every child workflow of a run next to its result, before the
project's workflow store is purged (the free plan holds 64 MB): runs/<run>/catalyst-children.json.

  scripts/catalyst.sh python scripts/keep_catalyst_children.py s0-look_again
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lookagain import config, target, trace   # noqa: E402

run = sys.argv[1]
r = json.loads((config.RUNS / run / "result.json").read_text())
kids = sorted({t["instance"] for t in trace.read(run) if t.get("instance") and t["instance"] not in r["instances"]})
out = {k: target.catalyst_record(k) for k in kids}
(config.RUNS / run / "catalyst-children.json").write_text(json.dumps(out, indent=1, default=str))
print(f"{run}: kept Catalyst's record of {sum(v is not None for v in out.values())} of {len(kids)} child workflows")
sys.exit(0 if all(v is not None for v in out.values()) else 1)
