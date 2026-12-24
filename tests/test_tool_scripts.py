"""The shell scripts: what they give other programs to see, and what they take away before a stand-in run."""

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from lookagain import settings

ROOT = Path(__file__).resolve().parents[1]


def test_nasikos_first_start_puts_no_secret_in_a_command_line(tmp_path):
    """Its own lines, run with a sed and an openssl that write down their arguments."""
    text = (ROOT / "scripts" / "nasiko.sh").read_text()
    block = re.search(r"^if \[ ! -f \.env \]; then\n.*?^fi$", text, re.S | re.M)
    assert block
    tools = tmp_path / "bin"
    tools.mkdir()
    for name in ("sed", "tr", "openssl", "mv", "cat"):
        real = shutil.which(name)
        (tools / name).write_text(f'#!/bin/sh\necho "{name} $*" >> "{tmp_path}/seen"\nexec {real} "$@"\n')
        (tools / name).chmod(0o755)
    names = ("SECRETS_ENCRYPTION_KEY", "JWT_SECRET", "AGENT_JWT_SECRET", "ADMIN_USERNAME", "ADMIN_PASSWORD")
    (tmp_path / ".env.example").write_text("".join(f"{n}=demo\n" for n in names) + "OTHER=stays\n")
    (tmp_path / "runs" / "secrets").mkdir(parents=True)
    env = {"PATH": f"{tools}:{os.environ['PATH']}", "ROOT": str(tmp_path)}
    subprocess.run(["bash", "-euo", "pipefail", "-c", block.group()], cwd=tmp_path, env=env, check=True)
    made = dict(x.split("=", 1) for x in (tmp_path / ".env").read_text().splitlines())
    seen = (tmp_path / "seen").read_text()
    assert made["ADMIN_USERNAME"] == "admin" and made["OTHER"] == "stays" and "sed" in seen
    secrets = [made[n] for n in names if n != "ADMIN_USERNAME"]
    assert len(set(secrets)) == 4 and all(len(s) >= 32 and s not in seen for s in secrets)
    login = tmp_path / "runs" / "secrets" / "nasiko.auth"
    assert login.read_text() == f"admin:{made['ADMIN_PASSWORD']}\n"
    assert login.stat().st_mode & 0o077 == 0 and (tmp_path / ".env").stat().st_mode & 0o077 == 0


def test_the_crash_run_takes_away_every_model_and_key():
    text = (ROOT / "scripts" / "crash_run.sh").read_text()
    lines = text[text.index('paid="$(') : text.index("NASIKO_OTLP_ENDPOINT\n")] + "NASIKO_OTLP_ENDPOINT\nenv"
    env = {"PATH": os.environ["PATH"], "py": sys.executable, **dict.fromkeys(settings.MODEL_SETTINGS, "x")}
    r = subprocess.run(["bash", "-euc", lines], cwd=ROOT, env=env, capture_output=True, text=True, check=True)
    left = {x.split("=")[0] for x in r.stdout.splitlines()}
    assert "PATH" in left and not left & set(settings.MODEL_SETTINGS)
