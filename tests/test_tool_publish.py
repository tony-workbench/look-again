"""scripts/publish.py against a local bare repository and a local web server: nothing leaves this computer."""

import contextlib
import functools
import http.server
import json
import os
import subprocess
import threading

import pytest

from scripts import publish, verify_report


def git(root, *argv):
    env = os.environ | {
        f"GIT_{who}_{what}": "t@example.com" if what == "EMAIL" else "Test"
        for who in ("AUTHOR", "COMMITTER")
        for what in ("NAME", "EMAIL")
    }
    return subprocess.run(
        ["git", "-C", str(root), *argv], capture_output=True, text=True, check=True, env=env
    ).stdout.strip()


def commit(root, text):
    (root / "demo" / "index.html").write_text(text)
    git(root, "add", "-A")
    git(root, "commit", "-qm", f"Say {text} on the page")
    return git(root, "rev-parse", "HEAD")


def report(root, commit_id, name="20260101T000000Z", **other):
    out = root / "runs" / "verify" / name
    out.mkdir(parents=True, exist_ok=True)
    row = {"failed": [], "not_run": [], "complete": True, "changed_while_running": []}
    row["files"] = verify_report.commit_files(root, commit_id)
    (out / "report.json").write_text(json.dumps(row | other))


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        pass


@contextlib.contextmanager
def serving(folder):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(folder)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/"
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def place(tmp_path, monkeypatch):
    """A clone with one published commit, a bare remote, and a site that shows what the remote's main holds."""
    root, bare, site = tmp_path / "clone", tmp_path / "remote.git", tmp_path / "site"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(root)], check=True)
    git(root, "remote", "add", "origin", str(bare))
    (root / "demo").mkdir()
    (root / "docs").mkdir()
    (root / ".gitignore").write_text("runs/\n")
    (root / "docs" / "releases.md").write_text("| Pushed | What |\n|---|---|\n")
    commit(root, "one")
    git(root, "push", "-q", "origin", "main")
    subprocess.run(["git", "clone", "-q", str(bare), str(site)], check=True)
    monkeypatch.setattr(publish, "POLL_S", 0.05)
    monkeypatch.setattr(publish, "WAIT_S", 10.0)
    monkeypatch.setattr(publish, "ipv4_first", lambda: None)
    with serving(site) as url:
        yield {"root": root, "bare": bare, "site": site, "url": url}


def answers(monkeypatch, said, then=lambda: None):
    def reply(prompt):
        then()
        return prompt.split("'")[1] if said == "yes" else said

    monkeypatch.setattr("builtins.input", reply)


def deploy_soon(place):
    """The site follows main a moment after the push, as a real deployment does."""

    def pull():
        for _ in range(100):
            git(place["site"], "fetch", "-q", "origin")
            if git(place["site"], "rev-parse", "origin/main") != git(place["site"], "rev-parse", "HEAD"):
                git(place["site"], "reset", "-q", "--hard", "origin/main")
                return
            threading.Event().wait(0.05)

    threading.Thread(target=pull, daemon=True).start()


def run(place, *argv):
    return publish.main([*argv, "--site", place["url"]], root=place["root"])


def on_main(place):
    return git(place["bare"], "rev-parse", "main")


def test_publish_checks_shows_asks_pushes_compares_and_records(place, monkeypatch, capsys):
    old, new = on_main(place), commit(place["root"], "two")
    report(place["root"], new)
    answers(monkeypatch, "yes", then=lambda: deploy_soon(place))
    assert run(place) == 0
    out = capsys.readouterr().out
    assert "M  demo/index.html" in out and "2 of 2" not in out and "1 of 1 files match" in out
    assert on_main(place) == new
    kept = json.loads(next((place["root"] / "runs" / "releases").glob("*.json")).read_text())
    assert (kept["commit"], kept["before"], kept["wrong"]) == (new, old, [])
    assert kept["pushed"].endswith("Z") and kept["pushed"] <= kept["site_checked"]
    log = (place["root"] / "docs" / "releases.md").read_text()
    assert new in log and old in log


def test_the_record_says_what_else_changed_and_how_long_it_took(place, monkeypatch, capsys):
    (place["root"] / "lookagain").mkdir()
    (place["root"] / "lookagain" / "a.py").write_text("x = 1")
    (place["root"] / "README.md").write_text("read")
    report(place["root"], commit(place["root"], "two"))
    answers(monkeypatch, "yes", then=lambda: deploy_soon(place))
    assert run(place) == 0 and run(place, "--rollback") == 0
    there, back = publish.records(publish.Place(place["root"], "origin", place["url"]))
    assert there["changed_outside_the_pages"] == back["changed_outside_the_pages"] == ["README.md", "lookagain"]
    assert 0 < there["took_s"] < 60 and 0 < back["took_s"] < 60
    out = capsys.readouterr().out
    assert "Outside the public pages: README.md, lookagain" in out and "The publication took" in out
    assert "The rollback took" in out


def test_a_change_of_the_pages_alone_is_recorded_as_such(place, monkeypatch, capsys):
    report(place["root"], commit(place["root"], "two"))
    answers(monkeypatch, "yes", then=lambda: deploy_soon(place))
    assert run(place) == 0
    row = publish.records(publish.Place(place["root"], "origin", place["url"]))[0]
    assert row["changed_outside_the_pages"] == [] and "Outside the public pages: nothing" in capsys.readouterr().out


def test_rollback_puts_the_earlier_commit_back(place, monkeypatch):
    old, new = on_main(place), commit(place["root"], "two")
    report(place["root"], new)
    answers(monkeypatch, "yes", then=lambda: deploy_soon(place))
    assert run(place) == 0
    assert run(place, "--rollback") == 0
    assert on_main(place) == old
    assert (place["site"] / "demo" / "index.html").read_text() == "one"


def test_the_old_commit_can_come_back_from_its_bundle_alone(place, tmp_path):
    here = publish.Place(place["root"], "origin", place["url"])
    old = on_main(place)
    bundle = publish.keep_old(here, old)
    other = tmp_path / "empty"
    subprocess.run(["git", "init", "-q", str(other)], check=True)
    git(other, "fetch", "-q", str(bundle), f"refs/releases/{old[:12]}")
    assert git(other, "rev-parse", "FETCH_HEAD") == old


@pytest.mark.parametrize("said", ["", "yes please", "publish"])
def test_nothing_is_pushed_without_the_typed_words(place, monkeypatch, said):
    old = on_main(place)
    report(place["root"], commit(place["root"], "two"))
    answers(monkeypatch, said)
    assert run(place) == 1
    assert on_main(place) == old


def test_uncommitted_changes_stop_it(place, capsys):
    report(place["root"], commit(place["root"], "two"))
    (place["root"] / "extra.txt").write_text("x")
    assert run(place) == 1
    assert "1 uncommitted" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("other", "why"),
    [
        ({"failed": ["tests"]}, "failed: tests"),
        ({"complete": False}, "only some"),
        ({"changed_while_running": ["a.py"]}, "changed while"),
        ({"files": {}}, "files differ"),
    ],
)
def test_a_report_that_does_not_stand_for_the_commit_stops_it(place, capsys, other, why):
    new = commit(place["root"], "two")
    report(place["root"], new, **other)
    assert run(place) == 1
    assert why in capsys.readouterr().err
    assert on_main(place) != new


def test_no_report_stops_it(place, capsys):
    commit(place["root"], "two")
    assert run(place) == 1
    assert "no report" in capsys.readouterr().err


def test_a_main_that_moved_meanwhile_is_not_overwritten(place, tmp_path, monkeypatch):
    report(place["root"], commit(place["root"], "two"))
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(place["bare"]), str(other)], check=True)

    def someone_pushes():
        commit(other, "theirs")
        git(other, "push", "-q", "origin", "main")

    answers(monkeypatch, "yes", then=someone_pushes)
    assert run(place) == 1
    assert git(place["bare"], "show", "main:demo/index.html") == "theirs"


def test_a_site_that_never_follows_is_reported_and_recorded(place, monkeypatch, capsys):
    report(place["root"], commit(place["root"], "two"))
    monkeypatch.setattr(publish, "WAIT_S", 0.2)
    answers(monkeypatch, "yes")
    assert run(place) == 1
    assert "--rollback" in capsys.readouterr().out
    kept = json.loads(next((place["root"] / "runs" / "releases").glob("*.json")).read_text())
    assert kept["wrong"] == ["demo/index.html: other content"]


def test_a_site_that_drifted_before_the_push_stops_it(place, capsys):
    report(place["root"], commit(place["root"], "two"))
    (place["site"] / "demo" / "index.html").write_text("changed by hand")
    assert run(place) == 1
    assert "does not serve" in capsys.readouterr().err


def test_the_root_page_is_served_and_compared_like_the_demo(place):
    (place["root"] / "index.html").write_text("to the demo")
    new = commit(place["root"], "two")
    assert set(publish.served_files(publish.Place(place["root"], "origin", ""), new)) == {
        "demo/index.html",
        "index.html",
    }
    assert publish.outside_the_pages(["index.html", "demo/a.js", "docs/index.html"]) == ["docs"]


def test_check_reads_and_changes_nothing(place, capsys):
    old = on_main(place)
    assert run(place, "--check") == 0
    assert "1 of 1 files match" in capsys.readouterr().out
    (place["site"] / "demo" / "index.html").unlink()
    assert run(place, "--check") == 1
    assert "status 404" in capsys.readouterr().out
    assert on_main(place) == old


@pytest.fixture
def three(place, monkeypatch):
    """Three commits published one after the other; the site is taken to match at once."""
    monkeypatch.setattr(publish, "compare_site", lambda place, commit: [])
    answers(monkeypatch, "yes")
    ids = [on_main(place)]
    for i, text in enumerate(("two", "three", "four")):
        ids.append(commit(place["root"], text))
        report(place["root"], ids[-1], name=f"2026010{i + 1}T000000Z")
        assert run(place) == 0
    return ids


def test_each_rollback_goes_one_publication_further_back(place, three, capsys):
    for want in reversed(three[:3]):
        assert run(place, "--rollback") == 0
        assert on_main(place) == want
    assert run(place, "--rollback") == 1
    assert "nothing before" in capsys.readouterr().err and on_main(place) == three[0]


def test_after_a_rollback_a_new_publication_goes_back_to_what_was_there(place, three):
    assert run(place, "--rollback") == 0
    new = commit(place["root"], "five")
    report(place["root"], new, name="20260109T000000Z")
    assert run(place) == 0 and on_main(place) == new
    assert run(place, "--rollback") == 0 and on_main(place) == three[2]
    assert run(place, "--rollback") == 0 and on_main(place) == three[1]


def test_a_commit_published_twice_goes_back_to_what_was_there_the_last_time(monkeypatch):
    def before(*public):
        rows = [{"what": "publication", "before": a, "commit": b} for a, b in zip(public, public[1:], strict=False)]
        monkeypatch.setattr(publish, "records", lambda place: rows)
        return publish.published_before(None, public[-1])

    assert before("A", "B", "C", "B") == "C"
    assert before("A", "B", "A") == "B"


def test_a_main_that_no_record_explains_needs_a_named_commit(place, three, capsys):
    theirs = commit(place["root"], "by hand")
    git(place["root"], "push", "-q", "origin", "HEAD:main")
    assert run(place, "--rollback") == 1
    assert "no record here" in capsys.readouterr().err and on_main(place) == theirs
    assert run(place, "--rollback", three[3][:10]) == 0 and on_main(place) == three[3]


def test_only_a_commit_that_was_public_can_be_put_back(place, three, capsys):
    never = commit(place["root"], "a draft")
    for name in (never, never[:9], "HEAD", "no-such-commit"):
        assert run(place, "--rollback", name) == 1
        assert "never on main" in capsys.readouterr().err and on_main(place) == three[3]


def test_a_commit_in_the_history_of_main_can_be_put_back_without_a_record(place, monkeypatch):
    monkeypatch.setattr(publish, "compare_site", lambda place, commit: [])
    answers(monkeypatch, "yes")
    first = on_main(place)
    commit(place["root"], "two")
    git(place["root"], "push", "-q", "origin", "main")
    assert run(place, "--rollback", first) == 0 and on_main(place) == first


@pytest.mark.parametrize("stop", [KeyboardInterrupt(), OSError("gone"), SystemExit(143)])
def test_a_wait_that_is_cut_leaves_the_record_of_the_push(place, monkeypatch, stop):
    old, new = on_main(place), commit(place["root"], "two")
    report(place["root"], new)
    answers(monkeypatch, "yes")

    def cut(*a):
        raise stop

    monkeypatch.setattr(publish, "wait_for_site", cut)
    with contextlib.suppress(OSError, SystemExit):
        assert run(place) == 1
    kept = json.loads(next((place["root"] / "runs" / "releases").glob("*.json")).read_text())
    assert (kept["commit"], kept["before"], kept["site"]) == (new, old, "not compared yet")
    assert (place["root"] / "docs" / "releases.md").read_text().count("not compared yet") == 1
    monkeypatch.undo()
    answers(monkeypatch, "yes")
    monkeypatch.setattr(publish, "ipv4_first", lambda: None)
    monkeypatch.setattr(publish, "wait_for_site", lambda *a: [])
    assert run(place, "--rollback") == 0 and on_main(place) == old


def test_a_line_goes_into_the_table_and_the_text_around_it_stays(tmp_path):
    (tmp_path / "docs").mkdir()
    log = tmp_path / "docs" / "releases.md"
    log.write_text("# Publications\n\nOne line each.\n\n| Pushed | What |\n|---|---|\n| first | x |\n\nThe end.\n")
    row = {"pushed": "2030-01-02T03:04:05Z", "what": "publication", "commit": "a", "before": "b"}
    row |= {"files_changed": 1, "site": "not compared yet"}
    place = publish.Place(tmp_path, "origin", "")
    publish.record(place, row)
    publish.record(place, row | {"site": "all match"})
    line = "| 2030-01-02T03:04:05Z | publication | `a` | `b` | 1 | all match |"
    want = f"# Publications\n\nOne line each.\n\n| Pushed | What |\n|---|---|\n| first | x |\n{line}\n\nThe end.\n"
    assert log.read_text() == want


def test_a_completed_publication_has_one_line_and_one_file(place, three):
    log = (place["root"] / "docs" / "releases.md").read_text()
    assert log.count("| publication |") == 3 and "not compared" not in log
    assert len(list((place["root"] / "runs" / "releases").glob("*.json"))) == 3


def test_skipped_tests_are_named_before_the_question(place, monkeypatch, capsys):
    new = commit(place["root"], "two")
    results = [{"id": "tests", "skipped": ["12 skipped: needs relate"]}, {"id": "lint", "skipped": []}]
    report(place["root"], new, not_run=["shell"], results=results)
    said = []

    def reply(prompt):
        said.append(capsys.readouterr().out)
        return ""

    monkeypatch.setattr("builtins.input", reply)
    assert run(place) == 1
    assert "not run: shell" in said[0] and "not run: tests: 12 skipped: needs relate" in said[0]


def test_a_failed_check_that_does_not_block_is_named_too():
    results = [
        {"id": "same-code", "state": "FAIL", "tier": "pending", "why": "exit code 1", "skipped": []},
        {"id": "tests", "state": "PASS", "tier": "block", "skipped": ["2 skipped: needs relate"]},
    ]
    assert verify_report.left_out({"not_run": ["shell"], "results": results}) == [
        "not run: shell",
        "failed, does not block: same-code (exit code 1)",
        "not run: tests: 2 skipped: needs relate",
    ]
