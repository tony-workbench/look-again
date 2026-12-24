"""The programs scripts/stack.sh starts, at one version each, with the SHA-256 of every file.

  python scripts/pins.py check               # compare what is installed with the hashes below
  python scripts/pins.py install relate      # download one, check it, put it in .tools/bin
  python scripts/pins.py install dapr        # daprd, placement and scheduler

Relate's hashes are the ones in its Homebrew formula at that version. Dapr publishes a hash per archive; `install`
checks the archive, then notes the hash of each file it unpacked in .tools/receipt.json. The darwin-arm64 Dapr
files below were measured on an installed 1.17.21. Nothing is installed outside this checkout.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import platform
import shutil
import sys
import tarfile
import urllib.request
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lookagain import settings  # noqa: E402

TOOLS = ROOT / ".tools"
RECEIPT = TOOLS / "receipt.json"
RELATE_VERSION, DAPR_VERSION = "1.5.0", "1.17.21"
DAPR = ("daprd", "placement", "scheduler")
RELATE_URL = "https://github.com/relatedb/relate/releases/download/v{version}/relate-{platform}"
DAPR_URL = "https://github.com/dapr/dapr/releases/download/v{version}/{name}_{platform}.tar.gz"
MAX_BYTES = 400_000_000

RELATE_SHA = {
    "darwin-arm64": "1f005bd8d1b7167446d6c95e4269905a331fa16197df86cb1476344fa1f03e5b",
    "darwin-amd64": "eb2df5b75b48c0983ac075242bdfa94f986bea63a621bf4ee9b24c65fc18e855",
    "linux-arm64": "37a104fa1a8e0b2fe5cb92c6e9e3a44631c44afe2edf94f1765888d53493e9d9",
    "linux-amd64": "fc4eec69a6bd1d6ece7a08fb058171d932aeee0ab4c53b6b8be194263a59dd1c",
}
DAPR_ARCHIVE_SHA = {
    ("daprd", "darwin-arm64"): "dcb765888cb5c88ad1d9453802989db4218a970b532f689d1c45c80bac14215f",
    ("placement", "darwin-arm64"): "b7d783268a5d172accd360e25d840d5eb642b46c5ed0ea50f8b9d0f4a8719c9a",
    ("scheduler", "darwin-arm64"): "1bc3aced5c079d16557ac3b1c2888fb3331d815ddea7d47918dab5d0df39c959",
    ("daprd", "linux-amd64"): "2bbcd9441b41e9ac26af07dea674297921295aca6aa56e67d1958eb670949f2a",
    ("placement", "linux-amd64"): "6c161b3b31552361e918f3d7120602602ad6534228d7272bce3e53d3936bf396",
    ("scheduler", "linux-amd64"): "fcab6580de3e473d1ba70795a6820f28345be1b8b4a6014c96c214aef7f4ddf0",
}
DAPR_FILE_SHA = {
    ("daprd", "darwin-arm64"): "6164462c1941d718433e0347fc2093bae78cc0ced8d97a2602297c0b936b6963",
    ("placement", "darwin-arm64"): "9252779a3efb688ae84d24877470818704203499301b18ada81d33e7977eb40d",
    ("scheduler", "darwin-arm64"): "5b4ee28176ff9be421ae4f45b8623553becce0ecbe92623ed2a4f4dace1f9744",
}


class PinError(RuntimeError):
    """A program is missing or is not the pinned file."""


@dataclass(frozen=True)
class Found:
    name: str
    path: Path | None
    state: str  # ok, missing, different, unknown
    says: str


def this_platform() -> str:
    machine = {"x86_64": "amd64", "amd64": "amd64", "arm64": "arm64", "aarch64": "arm64"}.get(
        platform.machine().lower(), platform.machine().lower()
    )
    return f"{platform.system().lower()}-{machine}"


def sha256(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _receipt() -> dict[str, str]:
    return json.loads(RECEIPT.read_text()) if RECEIPT.exists() else {}


def wanted(name: str) -> str | None:
    """The hash this program must have here; None when none is known for this platform."""
    if name == "relate":
        return RELATE_SHA.get(this_platform())
    return DAPR_FILE_SHA.get((name, this_platform())) or _receipt().get(name)


def locate(name: str) -> Path | None:
    """The copy in .tools/bin, else the installed one (Dapr's in DAPR_BIN, Relate on the PATH)."""
    own = TOOLS / "bin" / name
    if own.exists():
        return own
    if name in DAPR:
        there = Path(settings.find("DAPR_BIN") or Path.home() / ".dapr" / "bin") / name
        return there if there.exists() else None
    on_path = shutil.which(name)
    return Path(on_path).resolve() if on_path else None


def look(name: str) -> Found:
    version = RELATE_VERSION if name == "relate" else DAPR_VERSION
    what = "relate" if name == "relate" else "dapr"
    fix = f"python scripts/pins.py install {what}"
    path = locate(name)
    if path is None:
        return Found(name, None, "missing", f"not installed; {fix}")
    want = wanted(name)
    if want is None:
        return Found(name, path, "unknown", f"no hash is known for {this_platform()}; {fix}")
    if sha256(path) != want:
        return Found(name, path, "different", f"is not the {version} file this repository uses; {fix}")
    return Found(name, path, "ok", f"{version}, SHA-256 as pinned")


def require(name: str) -> str:
    """The path of the pinned program, or a PinError that says how to get it."""
    found = look(name)
    if found.state != "ok" or found.path is None:
        raise PinError(f"{name}: {found.says}")
    return str(found.path)


def _fetch(url: str, want: str) -> bytes:
    with urllib.request.urlopen(url, timeout=120) as reply:
        data = reply.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise PinError(f"{url} is larger than expected")
    if hashlib.sha256(data).hexdigest() != want:
        raise PinError(f"{url} does not have the pinned SHA-256; nothing was installed")
    return data


def _place(name: str, data: bytes) -> str:
    """Write the program beside its final name and rename it, so a cut never leaves half a file."""
    (TOOLS / "bin").mkdir(parents=True, exist_ok=True)
    out, part = TOOLS / "bin" / name, TOOLS / "bin" / f".{name}.part"
    part.write_bytes(data)
    part.chmod(0o755)
    part.replace(out)
    digest = hashlib.sha256(data).hexdigest()
    RECEIPT.write_text(json.dumps(_receipt() | {name: digest}, indent=1) + "\n")
    return digest


def install(what: str) -> None:
    here = this_platform()
    if what == "relate":
        want = RELATE_SHA.get(here)
        if not want:
            raise PinError(f"Relate has no release for {here}")
        _place("relate", _fetch(RELATE_URL.format(version=RELATE_VERSION, platform=here), want))
        return
    for name in DAPR:
        want = DAPR_ARCHIVE_SHA.get((name, here))
        if not want:
            raise PinError(f"no Dapr hash is pinned for {here}; add it to scripts/pins.py from Dapr's release page")
        url = DAPR_URL.format(version=DAPR_VERSION, name=name, platform=here.replace("-", "_"))
        with tarfile.open(fileobj=io.BytesIO(_fetch(url, want)), mode="r:gz") as tar:
            member = tar.extractfile(name)
            if member is None:
                raise PinError(f"{url} holds no {name}")
            _place(name, member.read())


def main() -> int:
    ap = argparse.ArgumentParser(description="Check or install the pinned Relate and Dapr programs.")
    ap.add_argument("command", choices=["check", "install"])
    ap.add_argument("what", nargs="?", choices=["relate", "dapr"])
    a = ap.parse_args()
    if a.command == "install":
        if not a.what:
            ap.error("say which: relate or dapr")
        install(a.what)
    names = ("relate", *DAPR) if not a.what else ("relate",) if a.what == "relate" else DAPR
    found = [look(n) for n in names]
    for f in found:
        print(f"{f.state:9} {f.name}: {f.says}")
    return 0 if all(f.state == "ok" for f in found) else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except PinError as e:
        raise SystemExit(str(e)) from None
