"""Route model calls and memory reads through Nasiko.

  python -m lookagain.nasiko setup            # shows what it would create or change, writes nothing
  python -m lookagain.nasiko setup --apply    # does it, and keeps the two tokens
  python -m lookagain.nasiko setup --apply --connector relate-2    # under another connector name

Model calls: Nasiko's LLM router (POST {URL}/v1/chat/completions, OpenAI format) with the look-again
agent's routing token. The agent's LLM config names a custom provider, the converter in fal_openai.py
(fal.ai's OpenRouter endpoint, or for a claude-* model the `claude` program signed in on this computer, behind
an OpenAI-compatible front), so the router records the call
(model, tokens, price) under our trace.
Memory reads: Nasiko's MCP gateway (POST {URL}/api/mcp) with the agent's gateway token; a connector
there points at Relate's read-only MCP server with the login that can only read.

Setup signs in as the server's admin, because Nasiko lets only an admin name an address on this computer as a
provider, and only its owner use it. A run then holds just the two tokens, which open the router and the gateway
and nothing else. Setup also makes the ordinary user `look-again` (its login is kept in
runs/secrets/nasiko-user.auth), which owns the runs' sessions and reads them back.

A provider or connector of the same name that points somewhere else is a conflict: it may belong to
another checkout, so setup says so and changes nothing. Both token files are in runs/secrets/, readable
by this user only. The routing token expires; run `setup --apply` again to renew it.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path

import httpx

from . import config, nasiko, settings
from .nasiko import data_of

# The Nasiko server runs in Docker, so it reaches this computer's own services by this name.
CONVERTER_URL = settings.text("LA_FAL_OPENAI_FOR_NASIKO")
RELATE_MCP_FOR_NASIKO = settings.text("LA_RELATE_MCP_FOR_NASIKO")
PROVIDER_NAME = "look-again fal converter"
CONFIG_NAME = "look-again via fal"
CONNECTOR_NAME = "relate-read-only"
USER_NAME = "look-again"


class Conflict(RuntimeError):
    """Something of that name exists with another address. Nothing was written."""


@dataclass(frozen=True)
class Change:
    what: str
    action: str  # create, update, keep, conflict
    why: str = ""

    def line(self) -> str:
        return f"{self.action:8} {self.what}" + (f": {self.why}" if self.why else "")


def _h(tok: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {tok}"}


def _keep(path: Path, obj: dict) -> None:
    _keep_text(path, json.dumps(obj, indent=1))


def _keep_text(path: Path, text: str) -> None:
    old = os.umask(0o077)
    try:
        path.write_text(text)
        os.chmod(path, 0o600)
    finally:
        os.umask(old)


def make_user() -> str:
    """The ordinary user this repository signs in as. Says what was done: kept, created or new login."""
    if nasiko.own_account():
        return "kept, the environment names the account"
    if nasiko.USER_FILE.exists():
        return "kept"
    h, url = _h(nasiko.admin_token()), f"{nasiko.URL}/api/users"
    body = {"username": USER_NAME, "email": f"{USER_NAME}@look-again.invalid", "display_name": "Look Again"}
    r = httpx.post(url, headers=h, timeout=20, json={**body, "role": "member", "is_superuser": False})
    said = "created"
    if r.status_code == 409:  # it exists and its login file is gone: Nasiko never shows a login twice
        rows = data_of(httpx.get(url, headers=h, timeout=20, params={"q": USER_NAME}))
        mine = next((u for u in rows if u.get("username") == USER_NAME), None)
        if mine is None or mine.get("is_superuser"):
            raise Conflict(f"Nasiko has another account in the way of the user '{USER_NAME}'")
        r = httpx.post(f"{url}/{mine['id']}/regenerate-credentials", headers=h, timeout=20)
        said = "new login"
    _keep_text(nasiko.USER_FILE, f"{USER_NAME}:{data_of(r)['access_secret']}\n")
    return said


def _wanted_config(label: str, model: str) -> dict:
    return {
        "name": CONFIG_NAME,
        "provider": label,
        "model": model,
        "pinned": True,
        "pinned_model": model,
        "fallback_models": [],
    }


def existing(tok: str, connector: str = CONNECTOR_NAME) -> dict[str, dict | None]:
    """What Nasiko has under our names. Only reads."""

    def listed(path: str) -> list[dict]:
        got = data_of(httpx.get(f"{nasiko.URL}{path}", headers=_h(tok), timeout=20))
        return got.get("created_by_you", []) if isinstance(got, dict) else got

    def named(rows: list[dict], key: str, name: str) -> dict | None:
        return next((r for r in rows if r.get(key) == name), None)

    return {
        "provider": named(listed("/api/custom-providers"), "display_name", PROVIDER_NAME),
        "config": named(listed("/api/llm-configs"), "name", CONFIG_NAME),
        "connector": named(listed("/api/mcp/connectors"), "name", connector),
    }


def _user_change() -> Change:
    known = nasiko.own_account() or nasiko.USER_FILE.exists()
    return Change(f"user '{USER_NAME}'", "keep" if known else "create", "an ordinary user, not an admin")


def plan(have: dict[str, dict | None], model: str, connector: str = CONNECTOR_NAME) -> list[Change]:
    out = [_user_change()]
    p, c, m = have["provider"], have["config"], have["connector"]
    if p is None:
        out.append(Change(f"provider '{PROVIDER_NAME}'", "create", CONVERTER_URL))
    elif p.get("base_url") not in (None, CONVERTER_URL):
        out.append(Change(f"provider '{PROVIDER_NAME}'", "conflict", f"it points at {p['base_url']}"))
    else:
        out.append(Change(f"provider '{PROVIDER_NAME}'", "update", "the converter's current secret"))
    if c is None:
        out.append(Change(f"model config '{CONFIG_NAME}'", "create", model))
    elif c.get("pinned_model") == model:
        out.append(Change(f"model config '{CONFIG_NAME}'", "keep", model))
    else:
        out.append(Change(f"model config '{CONFIG_NAME}'", "update", f"from {c.get('pinned_model')} to {model}"))
    if m is None:
        out.append(Change(f"connector '{connector}'", "create", RELATE_MCP_FOR_NASIKO))
    elif m.get("url") not in (None, RELATE_MCP_FOR_NASIKO):
        why = f"it points at {m['url']}; choose another name with --connector"
        out.append(Change(f"connector '{connector}'", "conflict", why))
    else:
        out.append(Change(f"connector '{connector}'", "keep", RELATE_MCP_FOR_NASIKO))
    out.append(Change("the agent's routing token and gateway token", "create", "kept in runs/secrets/"))
    return out


def _provider(tok: str, prov: dict | None) -> dict:
    """Register the converter as a custom provider, or refresh its secret."""
    from . import fal_openai

    h, url = _h(tok), nasiko.URL
    body = {"base_url": CONVERTER_URL, "api_key": fal_openai.secret()}
    if prov:  # the secret may have been made again; the router reads the row per call
        data_of(httpx.patch(f"{url}/api/custom-providers/{prov['id']}", headers=h, timeout=60, json=body))
        data_of(httpx.post(f"{url}/api/custom-providers/{prov['id']}/sync", headers=h, timeout=60))
        return prov
    body |= {"display_name": PROVIDER_NAME, "kind": "openai"}
    return data_of(httpx.post(f"{url}/api/custom-providers", headers=h, timeout=60, json=body))


def setup_llm(tok: str, aid: str, model: str, have: dict[str, dict | None]) -> dict:
    """Make an LLM config that pins `model` on the converter, attach that config to the agent, and keep the
    agent's routing token."""
    h, url, prov = _h(tok), nasiko.URL, _provider(tok, have["provider"])
    want, cfg = _wanted_config(prov["label"], model), have["config"]
    if cfg:
        data_of(httpx.patch(f"{url}/api/llm-configs/{cfg['id']}", headers=h, timeout=20, json=want))
        cfg_id = cfg["id"]
    else:
        made = data_of(httpx.post(f"{url}/api/llm-configs", headers=h, timeout=20, json=want))
        cfg_id = made.get("id") or made["llm_config"]["id"]
    attach = {"llm_config_id": cfg_id, "inbound_format": "openai", "pinned_model": model}
    data_of(httpx.patch(f"{url}/api/agents/{aid}/llm-config", headers=h, timeout=20, json=attach))
    t = data_of(httpx.post(f"{url}/api/agents/{aid}/llm-token", headers=h, timeout=20))
    out = {
        "agent_id": aid,
        "provider_id": prov["id"],
        "provider_label": prov["label"],
        "llm_config_id": cfg_id,
        "model": model,
        "base_url": CONVERTER_URL,
        "expires_at": t["expires_at"],
    }
    _keep(nasiko.LLM_FILE, {**out, "token": t["token"]})
    return out


def _new_connector(h: dict[str, str], name: str) -> dict:
    body = {
        "name": name,
        "display_name": "Relate (read-only)",
        "url": RELATE_MCP_FOR_NASIKO,
        "transport": "streamable_http",
        "auth_type": "basic",
        "basic_username": config.RELATE_READ_USER,
        "basic_password": config.RELATE_READ_PASSWORD,
        "description": "Look Again's run memory in Relate; offers only read_cypher and get_schema.",
    }
    return data_of(httpx.post(f"{nasiko.URL}/api/mcp/connectors", headers=h, timeout=60, json=body))


def setup_mcp(tok: str, aid: str, have: dict[str, dict | None], name: str = CONNECTOR_NAME) -> dict:
    """Register Relate's read-only MCP server as a connector, let the agent use it, and keep the agent's
    gateway token and the connector's tool prefix."""
    h, url = _h(tok), nasiko.URL
    con = have["connector"] or _new_connector(h, name)
    cid = con.get("connector_id") or con["id"]  # the list says connector_id, the create answer id
    if con.get("setup_status") not in (None, "active"):
        raise RuntimeError(f"connector {cid} is {con.get('setup_status')}: {con.get('setup_error')}")
    data_of(httpx.put(f"{url}/api/mcp/agents/{aid}/connectors/{cid}", headers=h, timeout=20, json={"enabled": True}))
    t = data_of(httpx.post(f"{url}/api/agents/{aid}/mcp-token", headers=h, timeout=20))
    out = {"agent_id": aid, "connector_id": cid, "prefix": tool_prefix(cid), "url": f"{url}/api/mcp"}
    _keep(nasiko.MCP_FILE, {**out, "token": t["token"]})
    return out


def tool_prefix(connector_id: str) -> str:
    """The gateway names a connector's tools `{first 16 hex of its id}__{tool}`."""
    return connector_id.replace("-", "")[:16]


def apply(tok: str, model: str, have: dict[str, dict | None], connector: str = CONNECTOR_NAME) -> dict:
    if clash := [c.line() for c in plan(have, model, connector) if c.action == "conflict"]:
        raise Conflict("; ".join(clash))
    aid = nasiko.agent_id(tok)
    return {"llm": setup_llm(tok, aid, model, have), "mcp": setup_mcp(tok, aid, have, connector)}


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m lookagain.nasiko setup", description="Route model calls and memory reads through Nasiko."
    )
    ap.add_argument("model", nargs="?", help="the model to pin (default: LA_MODEL)")
    ap.add_argument("--apply", action="store_true", help="write the changes; without it they are only shown")
    ap.add_argument("--connector", default=CONNECTOR_NAME, help="the connector's name in Nasiko")
    a = ap.parse_args(argv)
    model = a.model or settings.find("LA_MODEL") or "gemini-4-hydrogen"
    tok = nasiko.admin_token()
    have = existing(tok, a.connector)
    changes = plan(have, model, a.connector)
    print(f"Nasiko at {nasiko.URL}, agent {nasiko.AGENT_CARD['name']}", file=sys.stderr)
    for c in changes:
        print(c.line(), file=sys.stderr)
    if any(c.action == "conflict" for c in changes):
        print("Nothing was written: solve the conflict first.", file=sys.stderr)
        return 3
    if not a.apply:
        print("Nothing was written. Run it again with --apply to do this.", file=sys.stderr)
        return 0
    try:
        make_user()
        print(json.dumps(apply(tok, model, have, a.connector), indent=1))
    except Conflict as e:
        print(f"Stopped: {e}", file=sys.stderr)
        return 3
    return 0
