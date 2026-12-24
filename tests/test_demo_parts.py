"""The demo's bike pictures match what the page asks for: every piece the page names exists, with
its full-size picture, its close-up and its box, and every piece is drawn exactly once."""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PARTS = ROOT / "demo/img/parts"
P = json.loads((PARTS / "parts.json").read_text())
PIECES = (ROOT / "demo/shared/pieces.js").read_text()


def named_by_the_page() -> set[str]:
    maps = re.search(r"const BY_LINE = \{(.*?)\n\};.*?const BY_KIND = \{(.*?)\n\};", PIECES, re.S)
    assert maps, "demo/shared/pieces.js has no BY_LINE and BY_KIND"
    named = set(re.findall(r"'([a-z_]+)'", maps.group(1) + maps.group(2)))
    assert len(named) > 10, named
    return named


def test_every_piece_the_page_names_exists():
    ids = {p["id"] for p in P["pieces"]}
    assert named_by_the_page() <= ids, named_by_the_page() - ids


def test_every_piece_has_its_pictures_and_a_box_inside_the_picture():
    assert (PARTS / "bike.webp").stat().st_size > 0
    for p in P["pieces"]:
        for f in (f"piece-{p['id']}.webp", f"close-{p['id']}.webp"):
            assert (PARTS / f).stat().st_size > 0, f
        x0, y0, x1, y1 = p["box"]
        assert 0 <= x0 < x1 <= P["w"] and 0 <= y0 < y1 <= P["h"], p


def test_the_drawing_order_draws_every_piece_once():
    assert sorted(P["order"]) == sorted(p["id"] for p in P["pieces"])


def test_the_pictures_say_how_they_were_made():
    src = json.loads((PARTS / "source.json").read_text())
    assert src["model"].startswith("bytedance/seedream/v5.5/") and all(c["prompt"] for c in src["calls"])
