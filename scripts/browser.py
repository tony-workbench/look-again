"""Find a Chromium for the headless page checks: CHROME, else Playwright's own copy, else one on the PATH.

scripts/verify.py hands the one it found to the page tests, so what is found is also what is started.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lookagain import settings  # noqa: E402

CACHES = (Path.home() / "Library/Caches/ms-playwright", Path.home() / ".cache/ms-playwright")
SHELLS = "chromium_headless_shell-*/*/*headless*shell*"


def find() -> str | None:
    if named := settings.find("CHROME"):
        return named if Path(named).exists() else None
    for cache in CACHES:
        kept = [p for p in cache.glob(SHELLS) if p.is_file() and p.stat().st_mode & 0o111]
        if kept:
            return str(max(kept, key=lambda p: p.stat().st_mtime))
    # Chrome before Chromium: a plain Chromium build may have no decoder for the film
    names = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser")
    return next((p for n in names if (p := shutil.which(n))), None)


if __name__ == "__main__":
    print(find() or "")
