"""Deleting one run: shown first, everything named the same run and nothing else, never one still going."""

import httpx
import pytest

from lookagain import config, forget, graph, safety, target


@pytest.fixture
def kept(monkeypatch):
    done = []
    for run in ("f-one", "f-one-more"):
        (config.RUNS / run).mkdir(exist_ok=True)
        (config.RUNS / run / "trace.jsonl").write_text("{}\n")

    class Client:
        def purge_workflow(self, i):
            done.append(("dapr", i))

        def close(self):
            pass

    ids = {"COMPLETED": ["f-one-120000"]}
    monkeypatch.setattr(safety, "_instances", lambda run, states: [i for s in states for i in ids.get(s, [])])
    monkeypatch.setattr(target, "client", Client)
    monkeypatch.setattr(graph, "run", lambda q, **k: [{"n": 7}])
    monkeypatch.setattr(graph, "wipe_po", lambda po: done.append(("relate", po)))
    req = httpx.Request("GET", "http://supplier")
    monkeypatch.setattr(httpx, "get", lambda *a, **k: httpx.Response(200, json={"orders": [{}]}, request=req))
    monkeypatch.setattr(
        httpx, "delete", lambda url, **k: done.append(("supplier", url)) or httpx.Response(200, request=req)
    )
    return done, ids


def test_without_apply_nothing_is_deleted(kept, capsys):
    assert forget.main(["f-one"]) == 0
    assert not kept[0] and (config.RUNS / "f-one").exists()
    assert "7 nodes" in capsys.readouterr().out


def test_apply_deletes_that_run_everywhere_and_no_other(kept):
    assert forget.main(["f-one", "--apply"]) == 0
    assert [w for w, _ in kept[0]] == ["dapr", "relate", "supplier"]
    assert not (config.RUNS / "f-one").exists() and (config.RUNS / "f-one-more").exists()


def test_the_lock_files_of_its_order_lines_go_too(kept):
    locks = config.RUNS / "locks"
    locks.mkdir(exist_ok=True)
    for name in ("f-one-7-dk", "f-one-more-7-dk"):
        (locks / name).touch()
    assert forget.main(["f-one", "--apply"]) == 0
    assert not (locks / "f-one-7-dk").exists() and (locks / "f-one-more-7-dk").exists()


def test_a_run_still_going_is_refused(kept, capsys):
    kept[1]["RUNNING"] = ["f-one-120000"]
    assert forget.main(["f-one", "--apply"]) == 1
    assert "still going" in capsys.readouterr().err and (config.RUNS / "f-one").exists() and not kept[0]


def test_a_service_that_does_not_answer_keeps_the_folder(kept, monkeypatch):
    def off(*a, **k):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(httpx, "get", off)
    assert forget.main(["f-one", "--apply"]) == 1
    assert (config.RUNS / "f-one").exists()


@pytest.mark.parametrize("name", ["..", "../x", "a/b", "", "/etc"])
def test_a_name_that_is_a_path_is_refused(kept, name):
    assert forget.main([name, "--apply"]) == 1 and not kept[0]
