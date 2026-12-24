"""No test reaches another machine or this checkout's own runs and logins; neither does a program a test starts."""

import os
import shutil
import socket
import ssl
import subprocess
import sys
import urllib.request

import httpx
import pytest
from sitecustomize import LeftTheMachine

from lookagain import config, model, settings

OUTSIDE = "192.0.2.1"  # an address set aside for documentation, so nothing answers even without the block
WAYS = {
    "a name": lambda: socket.getaddrinfo("fal.run", 443),
    "an address": lambda: socket.create_connection((OUTSIDE, 443), 1),
    "a plain socket": lambda: socket.socket().connect((OUTSIDE, 443)),
    "a datagram": lambda: socket.socket(type=socket.SOCK_DGRAM).sendto(b"x", (OUTSIDE, 53)),
    "a datagram in parts": lambda: socket.socket(type=socket.SOCK_DGRAM).sendmsg([b"x"], [], 0, (OUTSIDE, 53)),
    "a TLS socket": lambda: (
        ssl.create_default_context().wrap_socket(socket.socket(), server_hostname="x").connect((OUTSIDE, 443))
    ),
    "httpx": lambda: httpx.get("https://fal.run", trust_env=False, timeout=1),
    "urllib": lambda: urllib.request.build_opener(urllib.request.ProxyHandler({})).open("https://fal.run", timeout=1),
}


@pytest.mark.parametrize("way", WAYS)
def test_a_test_cannot_reach_another_machine(way):
    with pytest.raises(LeftTheMachine):
        WAYS[way]()


def test_the_services_that_run_beside_the_project_are_not_reached():
    for name in ("LA_DISTRIBUTOR_URL", "LA_RELATE_HTTP", "LA_RELATE_MCP", "NASIKO_URL", "NEO4J_URI"):
        assert ":9" in settings.text(name), name
        port = int(settings.SETTINGS[name].default.rsplit(":", 1)[1].split("/")[0])
        with pytest.raises(LeftTheMachine):
            socket.create_connection(("127.0.0.1", port), 1)


def test_a_python_a_test_starts_cannot_either():
    code = "import socket; socket.create_connection(('192.0.2.1', 443), 1)"
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert r.returncode and "a test called 192.0.2.1" in r.stderr


@pytest.mark.parametrize("command", [["curl", "-sS", "--max-time", "5"], ["git", "ls-remote"]])
def test_curl_and_git_are_sent_to_a_closed_port(command):
    if not shutil.which(command[0]):
        pytest.skip(f"no {command[0]}")
    r = subprocess.run([*command, f"https://{OUTSIDE}/x.git"], capture_output=True, text=True, timeout=30)
    assert r.returncode and "127.0.0.1" in r.stderr


def test_this_machine_is_still_reached():
    with socket.create_server(("127.0.0.1", 0)) as server:
        socket.create_connection(server.getsockname(), 1).close()


def test_runs_and_logins_are_throwaway_for_a_test_and_for_what_it_starts():
    own = config.ROOT / "runs"
    code = "from lookagain import config; print(config.RUNS); print(config.secret_file('x'))"
    r = subprocess.run([sys.executable, "-c", code], cwd=config.ROOT, capture_output=True, text=True, check=True)
    for place in (str(config.RUNS), str(config.secret_file("x")), *r.stdout.split()):
        assert not place.startswith(str(own)) and place.startswith(os.path.dirname(os.environ["LA_RUNS_DIR"])), place


def test_no_key_or_model_of_this_machine_is_in_a_test():
    assert not [n for n, s in settings.SETTINGS.items() if s.secret and os.environ.get(n)]
    assert not model.real()
