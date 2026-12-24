"""Shared by all tests: throwaway folders, no way to another machine, and a console that takes the test client.

All of it is set in the environment before the code under test is loaded, so the programs a test starts get it too.

FastAPI's test client calls itself "testclient" and asks for "testserver". The console does not know
these names; they are added here, for tests only.
"""

import atexit
import os
import shutil
import sys
import tempfile
from pathlib import Path


def _throwaway(prefix: str) -> str:
    folder = tempfile.mkdtemp(prefix=prefix)
    atexit.register(shutil.rmtree, folder, ignore_errors=True)
    return folder


HERE = Path(__file__).resolve().parent
CLOSED = "http://127.0.0.1:9"  # nothing listens there: where curl and git are sent instead of the internet
sys.path.insert(0, str(HERE / "no_network"))
if not hasattr(sys.modules.get("sitecustomize"), "install"):
    sys.modules.pop("sitecustomize", None)  # the Python of Debian and Ubuntu has loaded one of its own
import sitecustomize as no_network  # noqa: E402

no_network.install()

os.environ |= {
    "LA_RUNS_DIR": _throwaway("la-test-"),
    "LA_SECRETS_DIR": _throwaway("la-test-secrets-"),
    "LA_ENV_FILE": "/dev/null",
    "PYTHONPATH": os.pathsep.join(filter(None, [str(HERE / "no_network"), os.environ.get("PYTHONPATH")])),
    **dict.fromkeys(("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"), CLOSED),
    "NO_PROXY": "localhost,127.0.0.1,::1",
    "no_proxy": "localhost,127.0.0.1,::1",
    "GIT_SSH_COMMAND": "false",
    "CLAUDE_BIN": "/dev/null",  # not a program: no test starts the one that is signed in here
    # the services this project runs beside itself: a test never reads or writes the ones that are up
    **dict.fromkeys(("LA_DISTRIBUTOR_URL", "LA_RELATE_HTTP", "NASIKO_URL"), CLOSED),
    "LA_RELATE_MCP": f"{CLOSED}/mcp",
    "NEO4J_URI": "bolt://127.0.0.1:9",
    "NEO4J_USERNAME": "none",
    "DAPR_GRPC_PORT": "9",
    "DAPR_HTTP_PORT": "9",
}

import pytest  # noqa: E402

from lookagain import settings  # noqa: E402

for _name, _setting in settings.SETTINGS.items():
    if _setting.secret or _name in (*settings.MODEL_SETTINGS, "LA_RELATE_AUTH_FILE"):
        os.environ.pop(_name, None)  # no key, no paid model, no login file of this machine's

from lookagain import rules, web  # noqa: E402

SHIPPED = {"names": frozenset(web.GATE.names), "local": frozenset(web.GATE.local)}


@pytest.fixture(autouse=True)
def console_takes_the_test_client():
    web.GATE.names.add("testserver")
    web.GATE.local.add("testclient")
    web.GATE.limits.clear()
    yield
    web.GATE.names.discard("testserver")
    web.GATE.local.discard("testclient")


def pytest_sessionfinish():
    rules.close_all()  # an open store writes its files again after the throwaway folder is gone
