"""A run's name from outside never reaches a folder that is something else."""

import argparse
import subprocess
import sys

import pytest

from lookagain import config, forget, harness, run_name, safety, web_state

NOT_RUNS = sorted(run_name.TAKEN) + ["Secrets", "GRAPH"]
NO_NAMES = ["", ".", "..", "../x", "a/b", "/etc", "x\\y", ".hidden", "a b", "a\n", "x" * 90, "-x"]


@pytest.fixture
def folders(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(safety, "_instances", lambda *a: pytest.fail("something was asked before the name was refused"))
    for name in (*run_name.TAKEN, "notes"):
        (config.RUNS / name).mkdir(parents=True)
        (config.RUNS / name / "keep").write_text("x")
    return config.RUNS


@pytest.mark.parametrize("name", NOT_RUNS + NO_NAMES + ["notes"])
def test_deleting_and_starting_a_run_refuse_what_is_not_one(folders, name):
    before = sorted(folders.rglob("*"))
    with pytest.raises(run_name.BadRunName):
        forget.forget(name, apply=True)
    with pytest.raises(run_name.BadRunName):
        harness.run_one("look_again", name)
    with pytest.raises(run_name.BadRunName):
        harness._empty_folder(name, "i")
    assert sorted(folders.rglob("*")) == before


def test_a_link_to_another_folder_is_no_run(folders, tmp_path):
    (tmp_path / "mine").mkdir()
    (tmp_path / "mine" / "trace.jsonl").write_text("")
    (folders / "s1").symlink_to(tmp_path / "mine")
    with pytest.raises(run_name.BadRunName):
        run_name.folder("s1")


def test_a_run_with_a_record_an_empty_folder_and_none_are_fine(folders):
    for name, file in (("a-1", "result.json"), ("a-2", "trace.jsonl"), ("a-3", "live-a-3-120000"), ("a-4", None)):
        (folders / name).mkdir()
        if file:
            (folders / name / file).write_text("{}")
        assert run_name.folder(name) == folders / name
    assert run_name.folder("not-there") == folders / "not-there"


@pytest.mark.parametrize("name", ["secrets", ".."])
def test_the_command_lines_and_the_console_use_the_same_check(folders, name):
    with pytest.raises(argparse.ArgumentTypeError):
        run_name.argument(name)
    assert not web_state._is_run(name) and web_state._is_run("s0-look_again")
    for argv in (
        ["lookagain.harness", "--run", name],
        ["lookagain.replay", name],
        ["lookagain.whatif", name],
        ["lookagain.nasiko", name],
        ["lookagain.safety", "stop", "--run", name],
        ["lookagain.forget", name],
        ["scripts.export_records", name],
        ["scripts.judge_exam", "--out", name],
    ):
        r = subprocess.run([sys.executable, "-m", *argv], capture_output=True, text=True, cwd=config.ROOT)
        assert r.returncode and ("run name" in r.stderr or "is not a run" in r.stderr), (argv, r.stderr[-400:])
