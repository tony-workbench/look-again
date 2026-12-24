"""scripts/catalyst_archive.py against a store kept in memory; Catalyst itself is never asked."""

import json
import subprocess

import httpx
import pytest

from scripts import catalyst_archive as ca


@pytest.fixture
def here(tmp_path, monkeypatch):
    monkeypatch.setattr(ca, "DIR", tmp_path / "archive")
    monkeypatch.setattr(ca, "OUTBOX", tmp_path / "outbox")
    ca.DIR.mkdir()
    ca.OUTBOX.mkdir()
    for n in ("a", "b"):
        flow = {"instanceId": n, "appId": "app", "runtimeStatus": "COMPLETED"}
        (ca.DIR / f"app-{n}.json").write_text(json.dumps({"workflow": flow, "history": [1, 2]}))
    monkeypatch.setattr(ca, "connect", lambda: pytest.fail("no settings are needed for this"))
    return tmp_path


class Kept:
    """The part of Catalyst the script uses."""

    def __init__(self, spoil=False):
        self.data, self.sent, self.spoil = {}, [], spoil

    def write(self, store, key, value):
        self.data[store, key] = "spoiled" if self.spoil else value

    def read(self, store, key):
        return self.data.get((store, key))

    def delete(self, store, key):
        self.data.pop((store, key), None)

    def publish(self, message):
        self.sent.append(message)


def run(monkeypatch, *argv):
    monkeypatch.setattr("sys.argv", ["catalyst_archive.py", *argv])
    return ca.main()


def test_without_apply_it_says_what_it_would_do_and_needs_no_settings(here, monkeypatch, capsys):
    (ca.OUTBOX / "state.jsonl").write_text(json.dumps({"store": "s", "key": "k", "value": "1"}) + "\n")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("ran something"))
    assert run(monkeypatch, "upload") == 0
    assert run(monkeypatch, "purge") == 0
    out = capsys.readouterr().out
    assert "would write archive/a" in out and "2 archives, 1 refused keys" in out
    assert "0 archived executions would be purged" in out
    assert not (ca.DIR / "uploaded.json").exists() and (ca.OUTBOX / "state.jsonl").exists()


def test_upload_reads_each_one_back_and_then_nothing_waits(here, monkeypatch, capsys):
    kept = Kept()
    monkeypatch.setattr(ca, "connect", lambda: kept)
    (ca.OUTBOX / "state.jsonl").write_text(
        "".join(json.dumps(x) + "\n" for x in (
            {"store": "s", "key": "k", "value": "1"},
            {"store": "s", "key": "k", "value": "2"},
            {"store": "s", "key": "look-again-stop", "value": "1"},
        ))
    )  # fmt: skip
    assert run(monkeypatch, "upload", "--apply") == 0
    assert kept.data["s", "k"] == 2 and ("s", "look-again-stop") not in kept.data
    assert ca.uploaded() == {"a", "b"}
    assert run(monkeypatch, "list") == 0
    assert "2 written to Catalyst, 0 waiting" in capsys.readouterr().out
    assert run(monkeypatch, "check", "a") == 0


def test_an_archive_that_reads_back_differently_does_not_count(here, monkeypatch):
    monkeypatch.setattr(ca, "connect", lambda: Kept(spoil=True))
    with pytest.raises(ca.ArchiveError, match="does not read back"):
        run(monkeypatch, "upload", "--apply")
    assert ca.uploaded() == set()


def test_only_archived_executions_are_purged(here, monkeypatch, capsys):
    (ca.DIR / "uploaded.json").write_text('["a"]')
    ran = []
    monkeypatch.setattr(subprocess, "run", lambda argv, **k: ran.append(argv) or subprocess.CompletedProcess(argv, 0))
    assert run(monkeypatch, "purge", "--apply") == 0
    assert [x[x.index("--instance-id") + 1] for x in ran] == ["a"]


def test_an_error_names_the_status_and_the_key_never_the_reply(monkeypatch):
    reply = httpx.Response(429, text="internal details", request=httpx.Request("POST", "http://x"))
    monkeypatch.setattr(httpx, "post", lambda *a, **k: reply)
    with pytest.raises(ca.ArchiveError) as e:
        ca.Store("http://x", {}).write("s", "k", 1)
    assert str(e.value) == "stopped at k: status 429"
