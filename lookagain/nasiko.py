"""Read a run's trace back from Nasiko, so the evidence shows what Nasiko itself recorded.

  python -m lookagain.nasiko <run>        # fetch every trace of the run, write runs/<run>/nasiko.json
  python -m lookagain.nasiko setup        # route model calls and memory reads through Nasiko (see below)

Needs NASIKO_URL (default http://localhost:8080, scripts/nasiko.sh) and a sign-in for that
server: NASIKO_TOKEN, or NASIKO_USERNAME and NASIKO_PASSWORD, or runs/nasiko.auth. Spans reach Nasiko over OTLP
(lookagain/trace.py); this asks Nasiko's own API, GET /api/observability/trace/{trace_id},
which reads them from Nasiko's trace store, so a span counts here only if Nasiko kept it.

Nasiko shows a trace only to the owner of the session its spans name (`session.id`, which is
the Diagrid instance ID). So before reading, this registers Look Again as an agent of the
signed-in user (POST /api/agents/discovered, idempotent) and ensures one Nasiko session per
instance (POST /api/observability/session/ensure); the run then appears under that agent in
Nasiko's dashboard.
The file keeps a summary: span and error counts, span names, models, token totals, latency and
the session; never a credential, the server's address or the text of an error.

With model calls and memory reads routed through Nasiko (`setup`, LA_MODEL_VIA=nasiko), each
trace also gets `nasiko_recorded`: what Nasiko's own LLM router recorded (its gen_ai.chat spans:
calls, tokens and the USD cost it priced them at) and how many requests its MCP gateway served,
all, before and after the first kill (the run's crash events) and per worker boot. `router_cost`
says whether Nasiko's price is an estimate (its FinOps estimated_cost for the agent over the
run's window; a custom provider's model has no price row, so it is).
A gateway tool call made by a discovered agent outside a Nasiko flow is filed under the agent's
owner with no session (the gateway's owner fallback), so it is not in
/api/observability/session/{id}/tool-calls; the gateway's request spans in the trace are counted instead.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time

import httpx

from . import config, trace

URL = os.environ.get("NASIKO_URL", "http://localhost:8080").rstrip("/")
AUTH_FILE = config.ROOT / "runs" / "nasiko.auth"


def token() -> str:
    if os.environ.get("NASIKO_TOKEN"):
        return os.environ["NASIKO_TOKEN"]
    user, pw = os.environ.get("NASIKO_USERNAME"), os.environ.get("NASIKO_PASSWORD")
    if not pw and AUTH_FILE.exists():   # written by scripts/nasiko.sh
        user, _, pw = AUTH_FILE.read_text().strip().partition(":")
    r = httpx.post(f"{URL}/api/auth/login", timeout=20, json={"username": user or "admin", "password": pw or ""})
    r.raise_for_status()
    body = r.json()
    return body.get("access_token") or body.get("token") or body["data"]["access_token"]


AGENT_CARD = {"name": "look-again", "version": "1",
              "description": "Durable AI buyer: a Dapr Workflow on Diagrid Catalyst with its memory in Relate.",
              "capabilities": {}, "skills": []}


def ensure(tok: str, instances: list[str]) -> str:
    """Register the agent and one session per Diagrid instance; returns the agent's catalog name."""
    h = {"Authorization": f"Bearer {tok}"}
    r = httpx.post(f"{URL}/api/agents/discovered", headers=h, timeout=20,
                   json={"machine": "look-again-harness", "agents": [{"card": AGENT_CARD}]})
    r.raise_for_status()
    agent = r.json()["agents"][0]["name"]
    for iid in instances:
        httpx.post(f"{URL}/api/observability/session/ensure", headers=h, timeout=20,
                   json={"session_id": iid, "agent_name": agent}).raise_for_status()
    return agent


# --- model calls and memory reads through Nasiko (`python -m lookagain.nasiko setup`) ----------
# Model calls: Nasiko's LLM router (POST {URL}/v1/chat/completions, OpenAI format) with the
# look-again agent's routing token. The agent's LLM config names a custom provider, the
# converter in fal_openai.py (fal.ai's OpenRouter endpoint behind an OpenAI-compatible front),
# so the router records the call (model, tokens, price) under our trace.
# Memory reads: Nasiko's MCP gateway (POST {URL}/api/mcp) with the agent's gateway token; a
# connector there points at Relate's read-only MCP server with Relate's Basic credential.
# Both files are under runs/ (gitignored), mode 0600, and hold a token: never print them.
LLM_FILE = config.RUNS / "nasiko-llm.json"
MCP_FILE = config.RUNS / "nasiko-mcp.json"
# The Nasiko server runs in Docker, so it reaches this Mac's loopback services by this name.
CONVERTER_URL = os.environ.get("LA_FAL_OPENAI_FOR_NASIKO", "http://host.docker.internal:8790/v1")
RELATE_MCP_FOR_NASIKO = os.environ.get("LA_RELATE_MCP_FOR_NASIKO", "http://host.docker.internal:7688/mcp")
PROVIDER_NAME = "look-again fal converter"
CONFIG_NAME = "look-again via fal"
CONNECTOR_NAME = "relate-read-only"


def _data(r: httpx.Response):
    """Nasiko's envelope {data, status_code, message}; the reason (never a credential) on failure."""
    if r.status_code >= 400:
        try:   # only the reason: the body of a refused request can repeat what was sent, keys included
            why = "; ".join(str(d.get("msg", ""))[:80] for d in r.json().get("detail", []) if isinstance(d, dict))
        except Exception:   # noqa: BLE001
            why = ""
        raise RuntimeError(f"{r.request.method} {r.request.url.path}: HTTP {r.status_code} {why}".rstrip())
    body = r.json()
    return body.get("data", body) if isinstance(body, dict) else body


def _keep(path, obj: dict) -> None:
    old = os.umask(0o077)
    try:
        path.write_text(json.dumps(obj, indent=1))
        os.chmod(path, 0o600)
    finally:
        os.umask(old)


def agent_id(tok: str) -> str:
    r = httpx.post(f"{URL}/api/agents/discovered", headers={"Authorization": f"Bearer {tok}"}, timeout=20,
                   json={"machine": "look-again-harness", "agents": [{"card": AGENT_CARD}]})
    return _data(r)["agents"][0]["id"]


def setup_llm(tok: str, aid: str, model: str | None = None) -> dict:
    """Register the converter as a custom provider (or refresh its secret), make an LLM config that
    pins `model` on it, attach that config to the agent, and keep the agent's routing token."""
    from . import fal_openai
    model = model or os.environ.get("LA_MODEL") or fal_openai.MODEL
    h = {"Authorization": f"Bearer {tok}"}
    mine = [p for p in _data(httpx.get(f"{URL}/api/custom-providers", headers=h, timeout=20))
            if p["display_name"] == PROVIDER_NAME]
    if mine:   # the secret may have been made again; the router reads the row per call
        prov = mine[0]
        _data(httpx.patch(f"{URL}/api/custom-providers/{prov['id']}", headers=h, timeout=60,
                          json={"base_url": CONVERTER_URL, "api_key": fal_openai.secret()}))
        _data(httpx.post(f"{URL}/api/custom-providers/{prov['id']}/sync", headers=h, timeout=60))
    else:
        prov = _data(httpx.post(f"{URL}/api/custom-providers", headers=h, timeout=60,
                                json={"display_name": PROVIDER_NAME, "base_url": CONVERTER_URL, "kind": "openai",
                                      "api_key": fal_openai.secret()}))
    label = prov["label"]
    cfg_body = {"name": CONFIG_NAME, "provider": label, "model": model, "pinned": True, "pinned_model": model,
                "fallback_models": []}
    cfgs = [c for c in _data(httpx.get(f"{URL}/api/llm-configs", headers=h, timeout=20)) if c["name"] == CONFIG_NAME]
    if cfgs:
        cfg = _data(httpx.patch(f"{URL}/api/llm-configs/{cfgs[0]['id']}", headers=h, timeout=20, json=cfg_body))
    else:
        cfg = _data(httpx.post(f"{URL}/api/llm-configs", headers=h, timeout=20, json=cfg_body))
    cfg_id = cfg.get("id") or (cfg.get("llm_config") or {}).get("id") or cfgs[0]["id"]
    _data(httpx.patch(f"{URL}/api/agents/{aid}/llm-config", headers=h, timeout=20,
                      json={"llm_config_id": cfg_id, "inbound_format": "openai", "pinned_model": model}))
    t = _data(httpx.post(f"{URL}/api/agents/{aid}/llm-token", headers=h, timeout=20))
    out = {"agent_id": aid, "provider_id": prov["id"], "provider_label": label, "llm_config_id": cfg_id,
           "model": model, "base_url": CONVERTER_URL, "token": t["token"], "expires_at": t["expires_at"]}
    _keep(LLM_FILE, out)
    return {k: v for k, v in out.items() if k != "token"}


def setup_mcp(tok: str, aid: str) -> dict:
    """Register Relate's read-only MCP server as a connector (Basic auth with Relate's credential),
    let the agent use it, and keep the agent's gateway token and the connector's tool prefix."""
    h = {"Authorization": f"Bearer {tok}"}
    listed = _data(httpx.get(f"{URL}/api/mcp/connectors", headers=h, timeout=20))
    have = [c for c in listed.get("created_by_you", []) if c.get("name") == CONNECTOR_NAME]
    if have and have[0].get("url") != RELATE_MCP_FOR_NASIKO:
        _data(httpx.patch(f"{URL}/api/mcp/connectors/{have[0]['connector_id']}", headers=h, timeout=60,
                          json={"url": RELATE_MCP_FOR_NASIKO}))
    con = have[0] if have else _data(httpx.post(
        f"{URL}/api/mcp/connectors", headers=h, timeout=60,
        json={"name": CONNECTOR_NAME, "display_name": "Relate (read-only)", "url": RELATE_MCP_FOR_NASIKO,
              "transport": "streamable_http", "auth_type": "basic",
              "basic_username": config.NEO4J_USER, "basic_password": config.NEO4J_PASSWORD,
              "description": "Look Again's run memory in Relate; offers only read_cypher and get_schema."}))
    cid = con.get("connector_id") or con["id"]   # the list says connector_id, the create answer id
    if con.get("setup_status") not in (None, "active"):
        raise RuntimeError(f"connector {cid} is {con.get('setup_status')}: {con.get('setup_error')}")
    _data(httpx.put(f"{URL}/api/mcp/agents/{aid}/connectors/{cid}", headers=h, timeout=20, json={"enabled": True}))
    t = _data(httpx.post(f"{URL}/api/agents/{aid}/mcp-token", headers=h, timeout=20))
    out = {"agent_id": aid, "connector_id": cid, "prefix": tool_prefix(cid),
           "url": f"{URL}/api/mcp", "token": t["token"]}
    _keep(MCP_FILE, out)
    return {k: v for k, v in out.items() if k != "token"}


def tool_prefix(connector_id: str) -> str:
    """The gateway names a connector's tools `{first 16 hex of its id}__{tool}`."""
    return connector_id.replace("-", "")[:16]


def setup(model: str | None = None) -> dict:
    tok = token()
    aid = agent_id(tok)
    return {"llm": setup_llm(tok, aid, model), "mcp": setup_mcp(tok, aid)}


def fetch(trace_id: str, tok: str, wait_s: float = 60) -> dict:
    """Nasiko indexes spans a few seconds after they arrive; retry until the trace is there."""
    t0 = time.time()
    while True:
        r = httpx.get(f"{URL}/api/observability/trace/{trace_id}", headers={"Authorization": f"Bearer {tok}"}, timeout=30)
        if r.status_code == 200 or time.time() - t0 > wait_s:
            return {"http_status": r.status_code, "body": r.json() if r.status_code == 200 else None}
        time.sleep(3)


def summarize(body: dict) -> dict:
    """What Nasiko kept for one trace (GET /api/observability/trace/{id} -> data.trace)."""
    tr = (body.get("data") or {}).get("trace") or body
    # span_lookup has every span; "spans" is only the top of the tree (children nest)
    spans = list((tr.get("span_lookup") or {}).values()) or tr.get("spans") or []
    keep, seen = [], set()
    for s in spans:
        sid = s.get("span_id") or s.get("spanId")
        if sid in seen:   # one span sent twice (live, then again after the run) counts once
            continue
        seen.add(sid)
        keep.append({"name": s.get("name") or "", "span_id": sid, "parent": s.get("parent_id"),
                     "status": s.get("status_code", s.get("status")), "message": s.get("status_message"),
                     "input_tokens": _int(s.get("input_tokens")), "output_tokens": _int(s.get("output_tokens")),
                     "model": s.get("model")})
    errors = [s for s in keep if _is_error(s["status"])]
    names: dict[str, int] = {}
    for s in keep:
        n = s["name"].split(" line ")[0]
        names[n] = names.get(n, 0) + 1
    models = sorted({s["model"] for s in keep if s["model"]})
    return {"spans": len(keep), "error_spans": len(errors),
            "error_examples": [{"name": s["name"], "reason": s["message"]} for s in errors[:12]],
            "boots": [s["name"] for s in keep if s["name"].startswith("worker boot")],
            "span_names": dict(sorted(names.items(), key=lambda kv: -kv[1])[:25]),
            "tokens": {"input": sum(s["input_tokens"] for s in keep), "output": sum(s["output_tokens"] for s in keep)},
            "models": models, "latency_ms": tr.get("latency_ms"),
            "session": tr.get("project_session_id")}


# --- what Nasiko's own router and gateway recorded for one trace -------------------------------
ROUTER_SPAN = "gen_ai.chat"   # the LLM router's span for a call it served (llm-router/src/handlers/chat.rs)


def _raw_id(enc: str | None) -> str | None:
    """Nasiko's API encodes span ids as base64 of 'Span:<hex>'."""
    if not enc:
        return None
    import base64
    try:
        return base64.b64decode(enc + "=" * (-len(enc) % 4)).decode().split(":", 1)[-1]
    except Exception:
        return enc


def _epoch(iso: str | None) -> float | None:
    if not iso:
        return None
    from datetime import datetime
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def span_detail(trace_id: str, span_id: str, tok: str) -> dict:
    r = httpx.get(f"{URL}/api/observability/span/{trace_id}/{span_id}", headers={"Authorization": f"Bearer {tok}"},
                  timeout=30)
    return ((r.json().get("data") or {}).get("span") or {}) if r.status_code == 200 else {}


def _agg(calls: list[dict]) -> dict:
    priced = [c["cost_usd"] for c in calls if c.get("cost_usd") is not None]
    return {"calls": len(calls), "input_tokens": sum(c["input_tokens"] for c in calls),
            "output_tokens": sum(c["output_tokens"] for c in calls), "cost_usd": round(sum(priced), 6),
            "unpriced_calls": len(calls) - len(priced)}


def _phases(items: list[dict], kills: list[float], boots: list[str], agg) -> dict:
    """All, before and after the first kill (by when the call started), and per worker boot."""
    out = {"all": agg(items)}
    if kills:
        out["before_kill"] = agg([c for c in items if c["start"] is not None and c["start"] < kills[0]])
        out["after_kill"] = agg([c for c in items if c["start"] is None or c["start"] >= kills[0]])
    out["by_boot"] = {b: agg([c for c in items if c["boot"] == b]) for b in boots if any(c["boot"] == b for c in items)}
    unknown = [c for c in items if c["boot"] not in boots]
    if unknown:
        out["by_boot"]["unknown"] = agg(unknown)
    return out


def nasiko_side(trace_id: str, body: dict, tok: str, instance: str, boots: list[str], kills: list[float]) -> dict:
    """The model calls Nasiko's LLM router served in this trace (its gen_ai.chat spans: model,
    provider, tokens and the USD cost Nasiko priced them at) and the requests its MCP gateway
    served (its `request POST /api/mcp` spans), each placed in the worker boot whose span the
    call named as parent (traceparent) and before or after the kill."""
    tr = (body.get("data") or {}).get("trace") or body
    lookup = tr.get("span_lookup") or {}
    by_enc = {s.get("id"): s for s in lookup.values()}
    boot_of_sid = {trace._sid(instance, "boot", b): b for b in boots}

    def boot(s: dict) -> str | None:
        for _ in range(6):
            pid = _raw_id(s.get("parent_id"))
            if pid in boot_of_sid:
                return boot_of_sid[pid]
            s = by_enc.get(s.get("parent_id")) or {}
            if not s:
                return None
        return None

    # The crew agent a router call belongs to: the call's traceparent names the worker's boot (the
    # agent's span is written when its task ends), so the agent is the one whose span covers the call.
    agents = [(_epoch(x.get("start_time")), _epoch(x.get("end_time")), re.sub(r" line \d+$", "", x["name"][6:]))
              for x in lookup.values() if (x.get("name") or "").startswith("agent ")]

    def agent(s: dict) -> str | None:
        t = _epoch(s.get("start_time"))
        inside = [(b - a, n) for a, b, n in agents if t is not None and a is not None and b is not None and a <= t <= b]
        return min(inside)[1] if inside else None

    calls, gateway, routes = [], [], {}
    for s in lookup.values():
        if s.get("name") == ROUTER_SPAN:
            d = span_detail(trace_id, s["span_id"], tok)
            calls.append({"start": _epoch(s.get("start_time")), "boot": boot(s), "agent": agent(s), "model": s.get("model"),
                          "provider": s.get("provider"), "input_tokens": _int(s.get("input_tokens")),
                          "output_tokens": _int(s.get("output_tokens")),
                          "cost_usd": ((d.get("cost_summary") or {}).get("total") or {}).get("cost")})
        elif s.get("name") == "request":
            a = (span_detail(trace_id, s["span_id"], tok).get("attributes") or {})
            route = (a.get("http") or {}).get("route") if isinstance(a.get("http"), dict) else a.get("http.route")
            routes[route or "?"] = routes.get(route or "?", 0) + 1
            if route == "POST /api/mcp":
                gateway.append({"start": _epoch(s.get("start_time")), "boot": boot(s)})
    starts = [c["start"] for c in calls if c["start"]]
    return {"router": {**_phases(calls, kills, boots, _agg),
                       "models": sorted({f"{c['provider']}/{c['model']}" for c in calls if c["model"]}),
                       "window": [min(starts), max(starts)] if starts else None,
                       "by_agent": {a: _phases([c for c in calls if (c["agent"] or "no agent") == a], kills, boots, _agg)
                                    for a in sorted({c["agent"] or "no agent" for c in calls})
                                    } if calls else {}},
            "gateway_requests": _phases(gateway, kills, boots, lambda xs: len(xs)),
            "server_requests": routes}


def cost_confidence(tok: str, agent: str, start: float, end: float) -> dict:
    """Whether Nasiko's price for the agent's calls in [start, end] is an estimate: its FinOps
    dashboard sums the cost of calls priced from inferred rates (a model with no price row, such as
    a custom provider's) as estimated_cost. The window is the agent's, so a run alongside another
    one of the same agent would share it."""
    from datetime import datetime, timezone
    iso = lambda t: datetime.fromtimestamp(t, timezone.utc).isoformat()   # noqa: E731
    r = httpx.get(f"{URL}/api/observability/finops/dashboard", headers={"Authorization": f"Bearer {tok}"}, timeout=60,
                  params={"agent_id": agent, "start_time": iso(start), "end_time": iso(end)})
    if r.status_code != 200:
        return {"http_status": r.status_code}
    sm = (r.json().get("data") or {}).get("summary") or {}
    return {"agent_cost_usd": sm.get("total_cost"), "estimated_usd": sm.get("estimated_cost"),
            "unpriced_calls": sm.get("unpriced_calls"), "operations": sm.get("total_operations"),
            "cost_estimated": bool(sm.get("estimated_cost")) or bool(sm.get("unpriced_calls"))}


def _is_error(st) -> bool:
    if isinstance(st, dict):
        st = st.get("code", st.get("status_code"))
    return str(st).lower() in ("2", "error", "status_code_error")


def _int(v) -> int:
    if isinstance(v, dict):
        v = v.get("intValue", v.get("int_value", 0))
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def record(run: str) -> dict:
    res = json.loads((config.RUNS / run / "result.json").read_text())
    tok = token()
    agent = ensure(tok, res["instances"])
    local = URL.split("//")[-1].split(":")[0].split("/")[0] in ("localhost", "127.0.0.1")
    out = {"server": "self-hosted" if local else "Nasiko Cloud", "agent": agent, "runs": {}}
    kills = sorted(e["ts"] for e in res.get("events", []) if e.get("what") == "crash")
    windows = []
    for iid in res["instances"]:
        tid = trace.trace_id(iid)
        got = fetch(tid, tok)
        entry = {"instance": iid, "trace_id": tid, "http_status": got["http_status"]}
        if got["http_status"] == 200:
            entry.update(summarize(got["body"]))
            entry["nasiko_recorded"] = nasiko_side(tid, got["body"], tok, iid, res.get("boots", []), kills)
            if w := entry["nasiko_recorded"]["router"]["window"]:
                windows.append(w)
        out["runs"][iid] = entry
    if windows:   # whether those prices are Nasiko's estimates
        aid = json.loads(LLM_FILE.read_text())["agent_id"] if LLM_FILE.exists() else agent_id(tok)
        out["router_cost"] = cost_confidence(tok, aid, min(w[0] for w in windows) - 5, max(w[1] for w in windows) + 300)
    out["kills"] = kills
    (config.RUNS / run / "nasiko.json").write_text(json.dumps(out, indent=1, default=str))
    return out


# --- Nasiko as a witness to the trace file ------------------------------------------------------
# Spans that are Nasiko's own or the run's frame, not trace.jsonl records.
OWN_SPANS = ("request", "gen_ai.chat", "worker boot", "purchase_run")


SAVED = "nasiko-spans.json"   # Nasiko's span list for a run, kept with its records (save_spans)


def _spans_from_nasiko(run: str, insts: list[str], here: set, tok: str | None, wait_s: float) -> dict:
    """{span id: span name} as Nasiko holds them for the run's trace, or {"why": ...}."""
    from . import trace
    tok, t0 = tok or token(), time.time()
    while True:   # Nasiko indexes spans a few seconds after they arrive
        got = fetch(trace.trace_id(insts[0]), tok, wait_s=wait_s)
        tr = ((got.get("body") or {}).get("data") or {}).get("trace") if got.get("body") else None
        if not tr:
            return {"why": f"Nasiko has no trace for this run (HTTP {got.get('http_status')})"}
        spans = {}
        for x in (tr.get("span_lookup") or {}).values():
            sid = x.get("span_id") or ""
            spans[sid if len(sid) == 16 else (_raw_id(sid) or sid)] = x.get("name") or ""
        if here <= set(spans) or time.time() - t0 > wait_s:
            return {"spans": spans}
        time.sleep(5)


def save_spans(run: str, tok: str | None = None) -> dict:
    """Read the run's span list from Nasiko's API and keep it as runs/<run>/nasiko-spans.json, so the
    witness comparison can be made again without Nasiko (witness(run, saved=True))."""
    import json as _json
    from . import config, trace
    r = _json.loads((config.RUNS / run / "result.json").read_text())
    insts = r.get("instances") or []
    here = {t["hash"][:16] for t in trace.read(run) if t.get("hash")}
    got = _spans_from_nasiko(run, insts, here, tok, 30) if insts else {"why": "no instance"}
    if got.get("spans") is not None and len(got["spans"]) < len(here):
        got["incomplete"] = f"{len(got['spans'])} spans for {len(here)} records after the wait"
    out = {"source": "Nasiko's trace API (span id and name of every span in the run's trace)",
           "trace_id": trace.trace_id(insts[0]) if insts else None, **got}
    (config.RUNS / run / SAVED).write_text(_json.dumps(out, indent=0, sort_keys=True))
    return out


def witness(run: str, tok: str | None = None, wait_s: float = 60, saved: bool = False) -> dict:
    """Compare trace.jsonl with the copy Nasiko kept. Each record went to Nasiko as it was written
    (and again after the run), with the start of its hash as the span id: a record edited or added
    here is missing from Nasiko, and a record removed here is still in Nasiko. Rewriting the hash
    chain and result.json together does not hide either. ok is None when Nasiko has no copy, or the
    run is from before span ids were hashes."""
    import json as _json
    from . import config, replay, trace
    r = _json.loads((config.RUNS / run / "result.json").read_text())
    insts = r.get("instances") or []
    if not insts:
        return {"ok": None, "why": "the run has no workflow instance"}
    recs = [t for t in trace.read(run) if t.get("hash")]
    here = {t["hash"][:16] for t in recs}
    if saved:   # the span list kept with the run's records (save_spans), not Nasiko itself
        f = config.RUNS / run / SAVED
        got = _json.loads(f.read_text()) if f.exists() else {"why": f"no {SAVED} kept for this run"}
    else:
        got = _spans_from_nasiko(run, insts, here, tok, wait_s)
    if "spans" not in got:
        return {"ok": None, "why": got.get("why")}
    spans = got["spans"]
    if not here & set(spans):
        return {"ok": None, "why": "this run's spans in Nasiko are not keyed by record hash (recorded before the witness)"}
    not_in_nasiko = [f"{t['kind']} {t['name']}" + (f" line {t['line']}" if t.get("line") else "")
                     for t in recs if t["hash"][:16] not in spans]
    gone_here = [n for sid, n in spans.items() if sid not in here and not n.startswith(OWN_SPANS)]
    cut = len(replay.chain(run).get("cut_by_kill") or [])   # a line a kill cut short has no hash to match
    ok = not not_in_nasiko and len(gone_here) <= cut
    return {"ok": ok, "records": len(recs), "in_nasiko": len(here & set(spans)),
            "not_in_nasiko": not_in_nasiko[:20], "n_not_in_nasiko": len(not_in_nasiko),
            "gone_here": gone_here[:20], "n_gone_here": len(gone_here), "cut_by_kill": cut,
            **({"incomplete": got["incomplete"]} if got.get("incomplete") else {})}


if __name__ == "__main__":
    if not sys.argv[1:] or sys.argv[1] in ("-h", "--help"):
        print(__doc__)
        sys.exit(0 if sys.argv[1:] else 2)
    if sys.argv[1:2] == ["spans"]:   # python -m lookagain.nasiko spans <run>...: keep each run's span list
        tok = token()   # one login for all of them: Nasiko limits logins
        for r in sys.argv[2:]:
            got = save_spans(r, tok)
            print(r, len(got.get("spans") or {}), got.get("why") or "")
        sys.exit(0)
    if sys.argv[1:2] == ["setup"]:
        print(json.dumps(setup(*sys.argv[2:3]), indent=1))
        sys.exit(0)
    for r in sys.argv[1:]:
        o = record(r)
        print(json.dumps({i: {k: v for k, v in e.items() if k in ("trace_id", "http_status", "spans", "error_spans", "boots")}
                          for i, e in o["runs"].items()}, indent=1))
        for i, e in o["runs"].items():   # the same trace in Nasiko's own web UI
            print(f"{URL}/sessions/{i}?trace={e['trace_id']}")
