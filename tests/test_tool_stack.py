"""scripts/stack.sh: it stops only what it started, refuses a port others hold, and never points a local run elsewhere."""

import http.server
import json
import os
import subprocess
import sys
import threading
import urllib.request

import pytest

from lookagain import config, settings
from scripts import doctor, pins, stack, stack_services
from scripts.stack_services import Service, StackError


@pytest.fixture(autouse=True)
def own_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(stack_services.pins, "require", lambda name: f"/not/started/{name}")


def free_port():
    with http.server.HTTPServer(("127.0.0.1", 0), http.server.BaseHTTPRequestHandler) as s:
        return s.server_port


def web(port, name="web", ask=None, folder="."):
    """A small service that answers GET /."""

    def answers():
        assert urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2).status == 200

    argv = [sys.executable, "-m", "http.server", "-b", "127.0.0.1", "-d", str(folder), str(port)]
    return Service(name=name, argv=argv, ports=(port,), ask=ask or answers, env={}, wait_s=15)


def test_up_notes_the_process_and_down_ends_it_and_closes_the_port(tmp_path, capsys):
    port = free_port()
    s = stack.start(web(port, folder=tmp_path))
    try:
        assert stack.is_open(port) and stack.alive(stack.read("web"))
        assert (config.RUNS / "pids").stat().st_mode & 0o777 == 0o700
        assert stack.down() == 0
        assert "web: stopped, ports closed" in capsys.readouterr().out
        assert not stack.is_open(port) and stack.read("web") is None
    finally:
        stack.stop(s)


def test_a_port_someone_else_holds_is_named_and_left_alone():
    server = http.server.HTTPServer(("127.0.0.1", 0), http.server.BaseHTTPRequestHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with pytest.raises(StackError, match=rf"port {server.server_port} for web is held by .*did not start"):
            stack.start(web(server.server_port))
        assert stack.read("web") is None and stack.is_open(server.server_port)
    finally:
        server.shutdown()
        server.server_close()


def test_a_service_that_answers_wrongly_is_not_ready_and_is_stopped(tmp_path):
    def wrong():
        raise AssertionError("not what it should say")

    port = free_port()
    service = web(port, ask=wrong, folder=tmp_path)
    with pytest.raises(StackError, match="does not answer correctly"):
        stack.start(Service(**{**service.__dict__, "wait_s": 2}))
    assert not stack.is_open(port)


def test_a_reused_process_id_is_never_stopped():
    """The note of a process that is gone may name an id some other program has now."""
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
    try:
        old = stack.Started("web", other.pid, "Mon Jan 1 00:00:00 2001", (), None, "")
        assert not stack.alive(old)
        stack.stop(old)
        assert other.poll() is None
    finally:
        other.kill()
        other.wait()


def test_a_note_cut_while_it_was_written_counts_as_none():
    (stack._pids() / "web.json").write_text('{"name": "web", "pid"')
    assert stack.read("web") is None
    assert stack.down() == 0


def test_two_commands_at_once_are_refused():
    with stack.only_one(), pytest.raises(StackError, match="another scripts/stack.sh"), stack.only_one():
        pass


def test_reset_deletes_nothing_without_yes(capsys):
    (config.RUNS / "graph").mkdir(parents=True)
    assert stack.reset(False) == 1
    assert (config.RUNS / "graph").exists() and "Nothing was deleted" in capsys.readouterr().out
    assert stack.reset(True) == 0
    assert not (config.RUNS / "graph").exists()


@pytest.mark.parametrize("uri", ["bolt://db.example.com:7687", "bolt://user:pw@127.0.0.1:7687", "bolt://10.0.0.5:7687"])
def test_a_local_start_refuses_another_machine(monkeypatch, uri):
    monkeypatch.setenv("NEO4J_URI", uri)
    with pytest.raises(StackError, match="NEO4J_URI"):
        stack_services.check_local("local")


def test_a_local_start_refuses_hosted_dapr_and_catalyst_allows_it(monkeypatch):
    monkeypatch.setenv("DAPR_API_TOKEN", "x")
    with pytest.raises(StackError, match="DAPR_API_TOKEN is set"):
        stack_services.check_local("local")
    stack_services.check_local("catalyst")


def test_the_offset_moves_default_ports_and_leaves_a_chosen_one(monkeypatch):
    for name in (
        "NEO4J_URI",
        "LA_DISTRIBUTOR_URL",
        "LA_RELATE_HTTP",
        "LA_RELATE_MCP",
        "DAPR_GRPC_PORT",
        "DAPR_HTTP_PORT",
    ):
        monkeypatch.delenv(name)  # conftest points them all at a closed port
    before = stack_services.ports()
    monkeypatch.setenv("LA_PORT_OFFSET", "100")
    monkeypatch.setenv("LA_REDIS_PORT", "6555")
    after = stack_services.ports()
    assert after["bolt"] == before["bolt"] + 100 and after["redis"] == 6555
    assert len(set(after.values())) == len(after)
    assert stack_services.exports(after)["NEO4J_URI"].endswith(str(after["bolt"]))


def test_no_key_reaches_a_program_that_is_not_ours(monkeypatch):
    monkeypatch.setenv("FAL_KEY", "x")
    monkeypatch.setenv("LA_TIME_SCALE", "10")
    outside = stack._clean_env({}, keep_settings=False)
    ours = stack._clean_env({}, keep_settings=True)
    assert "FAL_KEY" not in outside and "LA_TIME_SCALE" not in outside
    assert "FAL_KEY" not in ours and ours["LA_TIME_SCALE"] == "10"
    assert outside["PATH"] == os.environ["PATH"]


def test_the_two_relate_logins_differ_and_are_private(tmp_path):
    writer, reader = stack_services.relate_pair(stack_services.ports(), tmp_path / "graph", tmp_path / "relate.auth")
    logins = [(tmp_path / f).read_text().strip() for f in ("relate.auth", "relate-read.auth")]
    assert logins[0] != logins[1]
    assert all((tmp_path / f).stat().st_mode & 0o777 == 0o600 for f in ("relate.auth", "relate-read.auth"))
    for service, login in ((writer, logins[0]), (reader, logins[1])):
        assert login not in " ".join(service.argv), "a login in a command line can be read by everyone on the machine"
        assert login in service.env.values()


def test_dapr_listens_on_this_machine_only(tmp_path):
    for service in stack_services.dapr(stack_services.ports(), tmp_path):
        said = " ".join(service.argv)
        assert "127.0.0.1" in said and "0.0.0.0" not in said
        if service.name in ("placement", "scheduler"):
            assert "--healthz-listen-address 127.0.0.1" in said or "--healthz-listen-address=127.0.0.1" in said


def test_a_program_that_is_not_the_pinned_file_is_refused(tmp_path, monkeypatch):
    monkeypatch.undo()
    monkeypatch.setattr(pins, "TOOLS", tmp_path)
    monkeypatch.setattr(pins, "RECEIPT", tmp_path / "receipt.json")
    monkeypatch.setitem(pins.RELATE_SHA, pins.this_platform(), "0" * 64)
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "relate").write_text("#!/bin/sh\n")
    with pytest.raises(pins.PinError, match="is not the"):
        pins.require("relate")


def test_an_install_with_the_wrong_hash_leaves_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(pins, "TOOLS", tmp_path / "tools")
    (tmp_path / "file").write_bytes(b"something else")
    with pytest.raises(pins.PinError, match="nothing was installed"):
        pins._fetch((tmp_path / "file").as_uri(), "0" * 64)
    assert not (tmp_path / "tools").exists()


def test_settings_that_are_secret_are_marked(monkeypatch):
    named = [n for n in settings.SETTINGS if n.endswith(("_KEY", "_TOKEN", "_B64", "PASSWORD"))]
    assert named and all(settings.SETTINGS[n].secret for n in named if n != "LA_WEB_CERT_KEY")


def test_the_notes_are_plain_json():
    s = stack.Started("web", 1, "x", (1, 2), None, "log")
    assert json.loads(json.dumps(stack.asdict(s)))["ports"] == [1, 2]


def test_restarting_dapr_stops_the_sidecar_and_nothing_else(monkeypatch):
    stopped = []
    monkeypatch.setattr(stack, "read", lambda name: name)
    monkeypatch.setattr(stack, "stop", stopped.append)
    monkeypatch.setattr(stack, "up", lambda: 0)
    assert stack.restart_dapr() == 0 and stopped == ["daprd"]


def test_the_doctor_names_a_login_file_others_can_read(tmp_path, monkeypatch):
    monkeypatch.setattr(doctor, "ROOT", tmp_path)
    folder = tmp_path / "runs" / "secrets"
    folder.mkdir(parents=True, mode=0o700)
    for name, mode in (("a.auth", 0o600), ("b.json", 0o644)):
        (folder / name).write_text("the login itself")
        (folder / name).chmod(mode)
    lacking = [x for x in doctor.private_files() if not x.ok]
    assert [x.what for x in lacking] == ["b.json"] and "chmod 600 runs/secrets/b.json" in lacking[0].says
    assert "the login" not in lacking[0].says
