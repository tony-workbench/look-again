"""No secret, private path or real-looking address in any file under version control.

Scans every file `git ls-files` lists (text files; binaries such as the demo video are skipped), and every file
inside the packed records (records/*.tar.gz), for:
API keys (Google, Anthropic, OpenAI, GitHub, Slack, AWS), private key blocks, Google OAuth refresh
tokens, absolute home folders, email addresses outside the reserved example domains, and any
tracked `.env` file. A finding names the file, the line and the kind, never the value.

Fake keys in the tests are built at run time ("sk-ant-api03" + "A" * 40), so their source text is
too short to match; nothing here needs an exception for them.
"""

from __future__ import annotations

import re
import subprocess
import tarfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from lookagain.redact import KEYS, redact

ROOT = Path(__file__).resolve().parents[1]

BINARY_SUFFIXES = {
    ".mp4",
    ".mov",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".ico",
    ".zip",
    ".gz",
    ".pdf",
    ".woff",
    ".woff2",
    ".ttf",
    ".sqlite",
    ".db",
}

HOME_PATH = re.compile(r"/Users/[A-Za-z0-9._-]+/|/home/[A-Za-z0-9._-]+/|\b[A-Za-z]:\\Users\\[A-Za-z0-9._-]+")

EMAIL = re.compile(
    r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,})"
)  # a domain ends in letters: "499@2.10" is a price
RESERVED_DOMAINS = {
    "example.com",
    "example.org",
    "example.net",
    "example.edu",
}  # RFC 2606 and IANA, and their subdomains
RESERVED_ENDINGS = {"example", "test", "invalid", "localhost"}  # RFC 2606 top-level names


def _allowed_address(address: str, domain: str, path: str) -> bool:
    domain = domain.lower()
    if domain in RESERVED_DOMAINS or any(domain.endswith("." + d) for d in RESERVED_DOMAINS):
        return True
    if domain.rsplit(".", 1)[-1] in RESERVED_ENDINGS:
        return True
    local = address.split("@", 1)[0].lower()
    return domain.endswith("users.noreply.github.com") or local in ("noreply", "no-reply")


def tracked_files() -> list[str]:
    try:
        out = subprocess.run(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            cwd=ROOT,
            capture_output=True,
            check=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("not a git checkout")
    return [p for p in out.decode().split("\0") if p]


def read_text(path: str) -> str | None:
    if Path(path).suffix.lower() in BINARY_SUFFIXES:
        return None
    try:
        data = (ROOT / path).read_bytes()
    except OSError:  # listed but deleted in the working tree
        return None
    if b"\0" in data[:8192]:
        return None
    return data.decode("utf-8", errors="replace")


def findings_in(path: str, text: str) -> list[str]:
    """`file:line: kind` for each problem. The matched value is never part of the message."""
    out = []
    for number, line in enumerate(text.splitlines(), 1):
        for kind, pattern in KEYS.items():
            if pattern.search(line):
                out.append(f"{path}:{number}: {kind}")
        if HOME_PATH.search(line):
            out.append(f"{path}:{number}: absolute home folder")
        for match in EMAIL.finditer(line):
            if not _allowed_address(match.group(0), match.group(1), path):
                out.append(f"{path}:{number}: email address on a non-example domain ({match.group(1)})")
    return out


def packed_files(archive: Path) -> Iterator[tuple[str, bytes]]:
    """Every file in an archive, read in memory; nothing is unpacked."""
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar:
            if member.isfile() and (f := tar.extractfile(member)):
                yield f"{archive.name}/{member.name}", f.read()


def findings_in_packed(path: str, data: bytes) -> list[str]:
    """Text as in the tree. Of a binary file (Rulegate's Parquet tables) every readable run of characters, for keys and
    home folders; its other bytes look like addresses by chance, so addresses are only looked for in text."""
    if b"\0" not in data[:8192]:
        return findings_in(path, data.decode("utf-8", errors="replace"))
    runs = [r.decode("ascii") for r in re.findall(rb"[\x20-\x7e]{8,}", data)]
    kinds = [k for k, pattern in KEYS.items() if any(pattern.search(r) for r in runs)]
    if any(HOME_PATH.search(r) for r in runs):
        kinds.append("absolute home folder")
    return [f"{path}: {k}" for k in kinds]


def test_no_tracked_env_file():
    env_files = [
        p
        for p in tracked_files()
        if Path(p).name == ".env" or (Path(p).name.startswith(".env.") and Path(p).name != ".env.example")
    ]
    assert not env_files, f"tracked .env files: {env_files}"


def test_no_secret_home_path_or_real_address_in_any_tracked_file():
    problems, scanned = [], 0
    for path in tracked_files():
        text = read_text(path)
        if text is None:
            continue
        scanned += 1
        problems += findings_in(path, text)
    assert scanned > 50  # the scan really ran over the tree
    assert not problems, "\n".join(problems)


def test_the_packed_records_hold_none_either():
    archives = [p for p in tracked_files() if p.startswith("records/") and p.endswith(".tar.gz")]
    assert archives, "the packed records are gone; take this test out with them"
    problems, scanned = [], 0
    for path in archives:
        for name, data in packed_files(ROOT / path):
            scanned += 1
            problems += findings_in_packed(name, data)
    assert scanned > 500
    assert not problems, "\n".join(problems[:50])


def test_every_packed_file_kind_is_looked_into():
    """Another kind of archive in the tree would be skipped as binary: it needs a line here first."""
    kinds = {".zip", ".gz", ".sqlite", ".db"}
    found = [p for p in tracked_files() if Path(p).suffix in kinds]
    assert all(p.startswith("records/") and p.endswith(".tar.gz") for p in found), found


# --- the scanner itself ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "sample, kind",
    [
        ("AIza" + "x" * 35, "Google API key"),
        ("AQ." + "Ab" + "c" * 30, "Google OAuth access token"),
        ("1//0" + "g" * 40, "Google OAuth refresh token"),
        ("sk-ant-api03-" + "A" * 40, "Anthropic API key"),
        ("sk-proj-" + "a1" * 20, "OpenAI API key"),
        ("ghp_" + "a" * 36, "GitHub token"),
        ("github_pat_" + "a" * 30, "GitHub token"),
        ("xoxb-" + "1" * 12, "Slack token"),
        ("AKIA" + "A" * 16, "AWS access key"),
        ("-----BEGIN " + "RSA PRIVATE KEY-----", "private key block"),
        ("cd /Users/" + "someone/project", "absolute home folder"),
        ("see /home/" + "someone/x", "absolute home folder"),
        ("mail jane.doe@" + "realcompany.com", "email address on a non-example domain"),
    ],
)
def test_the_scan_catches_each_kind_without_printing_the_value(sample, kind):
    found = findings_in("sample.txt", f"x = {sample!r}")
    assert any(kind in f for f in found), found
    assert all(sample not in f for f in found)


def test_what_the_scan_calls_a_key_is_masked_before_it_is_kept():
    samples = {
        "Google API key": "AIza" + "x" * 35,
        "Google OAuth access token": "AQ." + "Ab" + "c" * 30,
        "Google OAuth refresh token": "1//0" + "g" * 40,
        "Anthropic API key": "sk-ant-api03-" + "A" * 40,
        "OpenAI API key": "sk-proj-" + "a1" * 20,
        "GitHub token": "github_pat_" + "a" * 30,
        "Slack token": "xoxb-" + "1" * 12,
        "AWS access key": "AKIA" + "A" * 16,
        "private key block": "-----BEGIN " + "RSA PRIVATE KEY-----\nMIIsecret\n-----END RSA PRIVATE KEY-----",
    }
    assert samples.keys() == KEYS.keys()  # a new kind needs a sample here
    for kind, sample in samples.items():
        assert KEYS[kind].search(sample), kind
        assert redact(f"it said {sample} and stopped") == "it said [removed] and stopped", kind


@pytest.mark.parametrize(
    "sample",
    [
        '"sk-ant-api03" + "A" * 40',  # a fake built at run time, as the tests do
        "owner@example.com, sam@outside.example.org, x@evil.invalid",
        "150502555+tony-workbench@users.noreply.github.com",
        "499@2.10+500@1.85",
        "/Users/<name>/ and ~/project",
    ],
)
def test_the_scan_lets_examples_and_placeholders_through(sample):
    assert findings_in("sample.txt", sample) == []


def test_a_key_inside_an_archive_is_found(tmp_path):
    import io

    key = "sk-ant-api03" + "A" * 40
    with tarfile.open(tmp_path / "x.tar.gz", "w:gz") as tar:
        for name, data in (("a.json", f'{{"k": "{key}"}}'.encode()), ("b.parquet", b"PAR1\0\0" + key.encode() + b"\0")):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    found = [x for name, data in packed_files(tmp_path / "x.tar.gz") for x in findings_in_packed(name, data)]
    assert {"x.tar.gz/a.json:1: Anthropic API key", "x.tar.gz/b.parquet: Anthropic API key"} <= set(found)
    assert key not in "".join(found)
