"""scripts/records_manifest.py: what the packed records are, and that a changed archive is noticed."""

import io
import json
import tarfile

import pytest

from scripts import records_manifest


def test_the_manifest_fits_the_packed_records():
    assert records_manifest.problems() == []


@pytest.fixture
def folder(tmp_path):
    result = {"commit": "abc", "engine": {"target": "local"}, "time_scale": 10.0, "events": [{"ts": 1.0}, {"ts": 5.0}]}
    trace = json.dumps({"kind": "model", "model": "m-1", "provider": "fal"}) + "\n" + '{"kind": "model", "cut'

    def pack(name, commit):
        with tarfile.open(tmp_path / name, "w:gz") as tar:
            for run in ("a", "b"):
                files = {"result.json": json.dumps({**result, "commit": commit}), "trace.jsonl": trace}
                for file, text in files.items():
                    info = tarfile.TarInfo(f"runs/{run}/{file}")
                    info.size = len(text)
                    tar.addfile(info, io.BytesIO(text.encode()))

    pack("one.tar.gz", "abc")
    records_manifest.write(tmp_path, tmp_path / "manifest.json")
    return tmp_path, pack


def test_an_archive_is_described_from_its_own_files(folder):
    path, _ = folder
    (one,) = json.loads((path / "manifest.json").read_text())["archives"]
    assert (one["runs"], one["commit"], one["engine"], one["model"]) == (2, "abc", "local", "m-1 through fal")
    assert one["first_event"] == "1970-01-01T00:00:01.000Z" and one["computer"] == "not recorded"


def test_a_changed_added_or_missing_archive_is_said(folder):
    path, pack = folder
    pack("one.tar.gz", "def")
    pack("two.tar.gz", "abc")
    said = "\n".join(records_manifest.problems(path, path / "manifest.json"))
    assert "one.tar.gz: sha256" in said and "one.tar.gz: commit is def" in said and "two.tar.gz: not in" in said
    (path / "one.tar.gz").unlink()
    assert "one.tar.gz: in the manifest" in "\n".join(records_manifest.problems(path, path / "manifest.json"))


def test_local_faults_goes_on_only_from_cases_made_on_the_same_code(tmp_path):
    from scripts import local_faults

    out = tmp_path / "faults.json"
    assert local_faults.made_before(out, "a", "c") == ([], [], [])
    good, bad, old = ({"number": n, "verdict": v} for n, v in ((1, "PASS"), (2, "FAIL"), (3, "BLOCKED")))
    out.write_text(
        json.dumps({"code_sha256": "a", "cases_sha256": "c", "runs": [good, bad], "earlier_attempts": [old]})
    )
    assert local_faults.made_before(out, "a", "c") == ([good, bad], [old], [])  # what did not pass stays
    assert local_faults.made_before(out, "b", "c") == ([], [], [])
    assert local_faults.made_before(out, "a", "other") == ([], [], [])  # case 3 may be another case now
