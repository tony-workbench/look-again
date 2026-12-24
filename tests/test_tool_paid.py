"""Paid requests: shown first, sent once, never redirected. Nothing here leaves the computer."""

import argparse
import http.server
import json
import threading

import pytest

from lookagain import config
from scripts import layer_parts, paid, voice

PNG = layer_parts.PNG + b"picture"


@pytest.fixture(autouse=True)
def own_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "RUNS", tmp_path / "runs")


@pytest.fixture
def service(monkeypatch):
    """A local stand-in for the paid service; `replies` says what it answers, `seen` what reached it."""
    seen, replies = [], []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            seen.append((self.path, dict(self.headers), body))
            status, head, reply = replies.pop(0) if replies else (200, {"character-cost": "7"}, b"sound")
            self.send_response(status)
            for k, v in head.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

        def do_GET(self):
            seen.append((self.path, dict(self.headers), b""))
            self.send_error(404)

        def log_message(self, format, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}/"
    monkeypatch.setattr(paid, "ENDPOINTS", (base,))
    yield argparse.Namespace(base=base, seen=seen, replies=replies)
    server.shutdown()
    server.server_close()


def job(service, text="hello", unit_price=0.01, max_usd=1.0, name="try"):
    item = paid.Item("one", service.base + "speak", {"model": "m", "text": text}, len(text), lambda: text.encode())
    return paid.Job(name, "characters", [item], unit_price, max_usd)


def note(name="try"):
    (f,) = (config.RUNS / "paid" / name).glob("*.json")
    return f


def test_an_approved_item_is_sent_once_and_recorded(service):
    j = job(service)
    j.approve(j.id)
    answer = j.send(j.items[0], {"x-key": "k-123"})
    assert answer.body == b"sound" and answer.charged == "character-cost: 7"
    row = json.loads(note().read_text())
    assert (row["state"], row["plan"], row["approved_usd"], row["charged"]) == ("done", j.id, 0.05, "character-cost: 7")
    assert "k-123" not in note().read_text()
    assert note().stat().st_mode & 0o777 == 0o600 and note().parent.stat().st_mode & 0o777 == 0o700
    with pytest.raises(paid.PaidError, match="already sent"):
        job(service).send(j.items[0], {})
    assert len(service.seen) == 1


def test_a_lost_answer_is_not_sent_again(service):
    service.replies.append((500, {}, b"private words of the service"))
    j = job(service)
    with pytest.raises(paid.PaidError, match="answered 500") as e:
        j.send(j.items[0], {})
    assert "private words" not in str(e.value)
    assert json.loads(note().read_text())["state"] == "failed"
    with pytest.raises(paid.PaidError, match="already sent"):
        j.send(j.items[0], {})
    assert len(service.seen) == 1


def test_a_redirect_is_refused_and_the_key_goes_nowhere_else(service):
    service.replies.append((302, {"Location": service.base + "elsewhere"}, b""))
    j = job(service)
    with pytest.raises(paid.PaidError, match="answered 302"):
        j.send(j.items[0], {"x-key": "k"})
    assert [path for path, _, _ in service.seen] == ["/speak"]


def test_only_the_shown_plan_can_be_approved(service):
    shown = job(service)
    for other in (job(service, text="hello!"), job(service, unit_price=0.02), job(service, max_usd=2.0)):
        with pytest.raises(paid.PaidError, match="something changed"):
            other.approve(shown.id)
    with pytest.raises(paid.PaidError, match="needs --unit-price"):
        job(service, unit_price=None).approve(shown.id)
    dear = job(service, max_usd=0.01)
    with pytest.raises(paid.PaidError, match="above the ceiling"):
        dear.approve(dear.id)


def test_the_stop_file_stops_before_the_next_item(service):
    (config.RUNS / "paid").mkdir(parents=True)
    (config.RUNS / "paid" / "STOP").touch()
    j = job(service)
    with pytest.raises(paid.PaidError, match="STOP"):
        j.send(j.items[0], {})
    assert not service.seen


def test_only_the_fixed_endpoints_take_a_job():
    item = paid.Item("one", "https://example.com/v1/x", {"model": "m"}, 1, lambda: b"")
    with pytest.raises(paid.PaidError, match=r"example\.com is not one"):
        paid.Job("try", "x", [item], 1, 1)


@pytest.mark.parametrize(
    "url",
    ["http://fal.media/a.png", "https://example.com/a.png", "https://fal.media.example.com/a.png", "file:///etc/hosts"],
)
def test_a_download_from_elsewhere_is_refused(tmp_path, url):
    with pytest.raises(paid.PaidError, match="refused to download"):
        paid.download(url, tmp_path / "a.png", PNG[:8])
    assert not list(tmp_path.glob("*.png*"))


def test_an_error_page_is_not_kept_as_a_picture(tmp_path, monkeypatch):
    monkeypatch.setattr(paid, "_read", lambda req, timeout: paid.Answer(b"<html>", 200, 0.1, None))
    with pytest.raises(paid.PaidError, match="not the kind of file"):
        paid.download("https://v3.fal.media/a.png", tmp_path / "a.png", PNG[:8])
    assert not list(tmp_path.iterdir())


def test_voice_shows_its_plan_and_sends_nothing(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(voice, "CLIPS", tmp_path / "clips")
    monkeypatch.setattr(paid, "_read", lambda *a: pytest.fail("sent"))
    monkeypatch.setattr("sys.argv", ["voice.py", "--unit-price", "0.0001", "--max-usd", "1"])
    assert voice.main() == 0
    out = capsys.readouterr().out
    characters = sum(len(s["say"]) for s in voice.scenes())
    assert f"{len(voice.scenes())} paid requests, {characters} characters, model {voice.MODEL}" in out
    assert "Nothing was sent" in out and "api.elevenlabs.io" in out


def test_voice_pays_only_with_the_plans_id_and_a_key(monkeypatch, tmp_path):
    clips = tmp_path / "clips"
    monkeypatch.setattr(voice, "CLIPS", clips)
    monkeypatch.setattr(voice, "ROOT", tmp_path)
    monkeypatch.setattr(voice, "scenes", lambda: [{"id": "s1", "say": "It asks first"}])
    sent = []
    monkeypatch.setattr(paid, "_read", lambda req, timeout: sent.append(req) or paid.Answer(b"mp3", 200, 0.1, None))
    base = ["voice.py", "--unit-price", "0.0001", "--max-usd", "1", "--spend"]
    monkeypatch.setattr("sys.argv", [*base, "wrong"])
    with pytest.raises(paid.PaidError, match="something changed"):
        voice.main()
    plan = paid.Job("voice", "characters", [voice.reading(voice.scenes()[0])], 0.0001, 1.0).id
    monkeypatch.setattr("sys.argv", [*base, plan])
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    with pytest.raises(paid.PaidError, match="needs ELEVENLABS_API_KEY"):
        voice.main()
    assert not sent
    monkeypatch.setenv("ELEVENLABS_API_KEY", "k")
    assert voice.main() == 0
    assert (clips / "s1.mp3").read_bytes() == b"mp3" and (clips / "s1.txt").read_text() == "It asks first"
    assert voice.main() == 0 and len(sent) == 1, "a clip that is there is not paid for again"


def test_layers_whose_download_was_cut_are_fetched_without_paying_again(monkeypatch, tmp_path):
    monkeypatch.setattr(layer_parts, "OUT", tmp_path)
    (tmp_path / "bike").mkdir()
    layers = [{"image": {"url": f"https://v3.fal.media/{i}.png"}, "name": f"part {i}"} for i in range(2)]
    (tmp_path / "bike" / "answer.json").write_text(json.dumps({"layers": layers}))
    fetched = []

    def cut(req, timeout):
        fetched.append(req.full_url)
        if len(fetched) == 2:
            raise paid.PaidError("no answer")
        return paid.Answer(PNG, 200, 0.1, None)

    monkeypatch.setattr(paid, "_read", cut)
    with pytest.raises(paid.PaidError):
        layer_parts.finish("bike")
    assert not (tmp_path / "bike" / "layers.json").exists() and (tmp_path / "bike" / "answer.json").exists()
    layer_parts.finish("bike")
    kept = (tmp_path / "bike" / "layers.json").read_text()
    assert [x["download"]["bytes"] for x in json.loads(kept)] == [len(PNG)] * 2
    assert "fal.media" not in kept and not (tmp_path / "bike" / "answer.json").exists()
