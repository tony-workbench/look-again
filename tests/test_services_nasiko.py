"""Setting up Nasiko: shown first, written only when asked, and never over somebody else's connector."""

import json
import os
import re

import httpx
import pytest

from lookagain import config, fal_openai, nasiko, nasiko_setup

CID = "a096c18b-c254-42a5-8008-d34b8d9319dd"


def forget_tokens() -> None:
    for f in (nasiko.LLM_FILE, nasiko.MCP_FILE, nasiko.USER_FILE, nasiko.ADMIN_FILE):
        f.unlink(missing_ok=True)


@pytest.fixture
def server(monkeypatch):
    """A Nasiko that answers from `rows` and remembers every request that writes."""
    rows = {"/api/custom-providers": [], "/api/llm-configs": [], "/api/mcp/connectors": {"created_by_you": []}}
    writes = []
    known = {"admin": "PW-ADMIN"}  # user -> password

    def answer(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content) if request.content else None
        if path == "/api/auth/login":
            ok = known.get(body["username"]) == body["password"]
            return httpx.Response(200 if ok else 401, json={"token": f"tok-{body['username']}"}, request=request)
        who = request.headers["authorization"].removeprefix("Bearer tok-")
        if path.startswith("/api/users"):
            assert who == "admin"
            if request.method == "GET":
                return httpx.Response(200, json={"data": rows.get("users", []), "total": 1})
            writes.append((request.method, path, body, who))
            if path == "/api/users" and rows.get("users"):
                return httpx.Response(409, text="username or email already exists")
            known["look-again"] = "PW-USER"
            return httpx.Response(201, json={"id": "u1", "username": "look-again", "access_secret": "PW-USER"})
        if request.method == "GET":
            return httpx.Response(200, json={"data": rows[path]})
        writes.append((request.method, path, body, who))
        made = {
            "/api/agents/discovered": {"agents": [{"id": "a1", "name": "look-again"}]},
            "/api/custom-providers": {"id": "p1", "label": "look-again-fal-converter"},
            "/api/llm-configs": {"id": "c1"},
            "/api/agents/a1/llm-token": {"token": "SECRET-LLM", "expires_at": "2027-01-01T00:00:00Z"},
            "/api/mcp/connectors": {"id": CID, "setup_status": "active"},
            "/api/agents/a1/mcp-token": {"token": "SECRET-MCP"},
        }
        return httpx.Response(200, json={"data": made.get(path, {})})

    client = httpx.Client(transport=httpx.MockTransport(answer))
    for m in ("get", "post", "patch", "put"):
        monkeypatch.setattr(httpx, m, getattr(client, m))
    monkeypatch.setattr(nasiko, "URL", "http://nasiko.test:8080")
    for name in ("NASIKO_TOKEN", "NASIKO_USERNAME", "NASIKO_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    forget_tokens()  # another test may have left some
    nasiko.ADMIN_FILE.write_text("admin:PW-ADMIN\n")
    yield rows, writes
    forget_tokens()


def test_setup_shows_what_it_would_do_and_writes_nothing(server, capsys):
    _, writes = server
    assert nasiko_setup.main(["gemini-4-hydrogen"]) == 0
    err = capsys.readouterr().err
    assert not writes and not nasiko.LLM_FILE.exists()
    assert "create" in err and "--apply" in err


def test_setup_apply_keeps_the_tokens_in_private_files_and_never_prints_them(server, capsys):
    _, writes = server
    assert nasiko_setup.main(["gemini-4-hydrogen", "--apply"]) == 0
    got = capsys.readouterr()
    assert (
        "SECRET" not in got.out + got.err
        and "PW-" not in got.out + got.err
        and fal_openai.secret() not in got.out + got.err
    )
    assert json.loads(got.out)["mcp"]["prefix"] == "a096c18bc25442a5"
    for f, tok in ((nasiko.LLM_FILE, "SECRET-LLM"), (nasiko.MCP_FILE, "SECRET-MCP")):
        assert json.loads(f.read_text())["token"] == tok and oct(os.stat(f).st_mode)[-3:] == "600"
    sent = {(m, p): b for m, p, b, _ in writes}
    prov = sent["POST", "/api/custom-providers"]
    assert prov["kind"] == "openai" and prov["api_key"] == fal_openai.secret()
    assert sent["POST", "/api/llm-configs"]["pinned_model"] == "gemini-4-hydrogen"
    con = sent["POST", "/api/mcp/connectors"]
    assert con["auth_type"] == "basic" and con["basic_username"] == config.RELATE_READ_USER


def test_setup_is_the_admins_and_everything_else_the_ordinary_users(server):
    _, writes = server
    with pytest.raises(RuntimeError, match="lookagain.nasiko user"):  # reading never falls back to the admin
        nasiko.token()
    assert nasiko_setup.main(["gemini-4-hydrogen", "--apply"]) == 0
    assert {who for _, _, _, who in writes} == {"admin"}
    user = next(b for _, p, b, _ in writes if p == "/api/users")
    assert user["is_superuser"] is False and user["role"] == "member"
    assert oct(os.stat(nasiko.USER_FILE).st_mode)[-3:] == "600"
    writes.clear()
    nasiko.ensure(nasiko.token(), ["run-120000"])
    assert {who for _, _, _, who in writes} == {"look-again"}


def test_a_price_nobody_can_see_is_not_called_exact(monkeypatch):
    monkeypatch.setattr(httpx, "get", lambda *a, **k: httpx.Response(200, json={"data": {"summary": {}}}))
    assert "cost_estimated" not in nasiko.cost_confidence("t", "a1", 0.0, 1.0)


def test_a_lost_login_is_made_again_and_never_for_an_admin(server):
    rows, writes = server
    rows["users"] = [{"id": "u9", "username": "look-again-2"}, {"id": "u1", "username": "look-again"}]
    assert nasiko_setup.make_user() == "new login"
    assert writes[-1][1] == "/api/users/u1/regenerate-credentials" and nasiko.token() == "tok-look-again"
    assert nasiko_setup.make_user() == "kept"
    nasiko.USER_FILE.unlink()
    rows["users"][1]["is_superuser"] = True
    with pytest.raises(nasiko_setup.Conflict):
        nasiko_setup.make_user()


def test_an_account_named_in_the_environment_is_used_as_it_is(server, monkeypatch):
    _, writes = server
    monkeypatch.setenv("NASIKO_TOKEN", "tok-mine")
    assert nasiko_setup.make_user().startswith("kept") and nasiko.token() == "tok-mine" and not writes


@pytest.mark.parametrize("kind", ["connector", "provider"])
def test_one_that_points_elsewhere_is_a_conflict_and_nothing_is_written(server, capsys, kind):
    rows, writes = server
    if kind == "connector":
        row = {"name": nasiko_setup.CONNECTOR_NAME, "url": "http://other:7688/mcp", "connector_id": CID}
        rows["/api/mcp/connectors"]["created_by_you"].append(row)
    else:
        row = {"display_name": nasiko_setup.PROVIDER_NAME, "base_url": "http://other:1/v1", "id": "p9", "label": "x"}
        rows["/api/custom-providers"].append(row)
    assert nasiko_setup.main(["gemini-4-hydrogen", "--apply"]) == 3
    err = capsys.readouterr().err
    assert re.search(r"conflict +" + kind, err) and "other" in err and not writes
    if kind == "connector":  # another name is free
        assert nasiko_setup.main(["gemini-4-hydrogen", "--apply", "--connector", "relate-2"]) == 0


def test_a_token_near_its_end_is_said_before_a_run(capsys):
    end = nasiko._epoch("2027-01-31T00:00:00Z")
    nasiko.LLM_FILE.write_text(json.dumps({"token": "x", "expires_at": "2027-01-31T00:00:00Z"}))
    try:
        assert nasiko.warn_if_token_ends(end - 40 * 86400) is None
        assert "expires in 10 days" in (nasiko.warn_if_token_ends(end - 10 * 86400) or "")
        assert "has expired" in (nasiko.warn_if_token_ends(end + 5) or "")
        assert "setup --apply" in capsys.readouterr().err
    finally:
        nasiko.LLM_FILE.unlink()
    assert nasiko.warn_if_token_ends() is None


def test_only_a_missing_span_counts_as_empty(monkeypatch):
    status = {"now": 404}
    req = httpx.Request("GET", "http://nasiko.test")
    monkeypatch.setattr(httpx, "get", lambda *a, **k: httpx.Response(status["now"], request=req, json={}))
    assert nasiko.span_detail("t", "s", "tok") == {}
    status["now"] = 503
    with pytest.raises(httpx.HTTPStatusError):
        nasiko.span_detail("t", "s", "tok")
