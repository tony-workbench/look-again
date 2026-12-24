"""Read a run's trace back from Nasiko, so the record shows what Nasiko itself kept.

  python -m lookagain.nasiko <run>        # fetch every trace of the run, write runs/<run>/nasiko.json
  python -m lookagain.nasiko spans <run>  # keep Nasiko's span list for the run (nasiko-spans.json)
  python -m lookagain.nasiko user         # make the ordinary Nasiko user everything here signs in as
  python -m lookagain.nasiko setup        # route model calls and memory reads through Nasiko (nasiko_setup.py)

Needs NASIKO_URL (default http://localhost:8080, scripts/nasiko.sh) and a sign-in for that
server: NASIKO_TOKEN, or NASIKO_USERNAME and NASIKO_PASSWORD, or runs/secrets/nasiko-user.auth, the ordinary
user that `user` and `setup --apply` make. The server's admin (runs/secrets/nasiko.auth) is used by those two
only. That user owns the agent and the sessions of the runs, so it can read them; for runs made under another
account, name that account in NASIKO_USERNAME and NASIKO_PASSWORD. Spans reach Nasiko over OTLP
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

import base64
import json
import re
import sys
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

import httpx

from . import config, run_name, settings, trace
from .log import error_code, log
from .version import code_version

URL = settings.text("NASIKO_URL").rstrip("/")
ADMIN_FILE = config.secret_file("nasiko.auth")  # written by scripts/nasiko.sh; used in setup only
USER_FILE = config.secret_file("nasiko-user.auth")  # the ordinary user, written by nasiko_setup.make_user
# The agent's tokens for the LLM router and the MCP gateway, written by `setup --apply` (nasiko_setup.py).
LLM_FILE = config.secret_file("nasiko-llm.json")
MCP_FILE = config.secret_file("nasiko-mcp.json")
RENEW_DAYS = 30


def own_account() -> bool:
    """The environment names the account to use, so no user is made here."""
    return bool(settings.find("NASIKO_TOKEN") or settings.find("NASIKO_PASSWORD"))


def token() -> str:
    """Signed in as the account the environment names, else as the ordinary user."""
    return _sign_in(USER_FILE, "python -m lookagain.nasiko user")


def admin_token() -> str:
    """Signed in as the account the environment names, else as the server's admin. For setup only."""
    return _sign_in(ADMIN_FILE, "scripts/nasiko.sh")


def _sign_in(file: Path, made_by: str) -> str:
    if settings.find("NASIKO_TOKEN"):
        return settings.text("NASIKO_TOKEN")
    if settings.find("NASIKO_PASSWORD"):
        user, pw = settings.find("NASIKO_USERNAME") or "admin", settings.text("NASIKO_PASSWORD")
    elif file.exists():
        user, _, pw = file.read_text().strip().partition(":")
    else:
        raise RuntimeError(f"no login for Nasiko in runs/secrets/{file.name}: run {made_by}")
    r = httpx.post(f"{URL}/api/auth/login", timeout=20, json={"username": user, "password": pw})
    r.raise_for_status()
    body = r.json()
    return body.get("access_token") or body.get("token") or body["data"]["access_token"]


AGENT_CARD = {
    "name": "look-again",
    "version": "1",
    "description": "Durable AI buyer: a Dapr Workflow on Diagrid Catalyst with its memory in Relate.",
    "capabilities": {},
    "skills": [],
}


def _registered(tok: str) -> dict:
    """Register Look Again as an agent of the signed-in user (the same one each time)."""
    body = {"machine": "look-again-harness", "agents": [{"card": AGENT_CARD}]}
    h = {"Authorization": f"Bearer {tok}"}
    return data_of(httpx.post(f"{URL}/api/agents/discovered", headers=h, timeout=20, json=body))["agents"][0]


def ensure(tok: str, instances: list[str]) -> str:
    """Register the agent and one session per Diagrid instance; returns the agent's catalog name."""
    agent = _registered(tok)["name"]
    for iid in instances:
        httpx.post(
            f"{URL}/api/observability/session/ensure",
            headers={"Authorization": f"Bearer {tok}"},
            timeout=20,
            json={"session_id": iid, "agent_name": agent},
        ).raise_for_status()
    return agent


def data_of(r: httpx.Response) -> dict:
    """Nasiko's envelope {data, status_code, message}; the reason (never a credential) on failure."""
    if r.status_code >= 400:
        try:  # only the reason: the body of a refused request can repeat what was sent, keys included
            why = "; ".join(str(d.get("msg", ""))[:80] for d in r.json().get("detail", []) if isinstance(d, dict))
        except (ValueError, AttributeError, TypeError):  # no JSON, or another shape: the status says enough
            why = ""
        raise RuntimeError(f"{r.request.method} {r.request.url.path}: HTTP {r.status_code} {why}".rstrip())
    body = r.json()
    return body.get("data", body) if isinstance(body, dict) else body


def agent_id(tok: str) -> str:
    return _registered(tok)["id"]


def token_days_left(now: float | None = None) -> float | None:
    """Days until the routing token runs out; None without a token file or a date in it."""
    if not LLM_FILE.exists():
        return None
    ends = _epoch(json.loads(LLM_FILE.read_text()).get("expires_at"))
    return None if ends is None else (ends - (now or time.time())) / 86400


def warn_if_token_ends(now: float | None = None) -> str | None:
    """Said before a run goes through Nasiko's router: with an expired token every model call fails."""
    left = token_days_left(now)
    if left is None or left > RENEW_DAYS:
        return None
    when = "has expired" if left <= 0 else f"expires in {left:.0f} days"
    msg = f"Nasiko's routing token {when}: renew it with python -m lookagain.nasiko setup --apply"
    log("nasiko_token_ends", "warning", days_left=round(left, 1))
    print(msg, file=sys.stderr)
    return msg


def fetch(trace_id: str, tok: str, wait_s: float = 60) -> dict:
    """Nasiko indexes spans a few seconds after they arrive; retry until the trace is there."""
    t0 = time.time()
    while True:
        r = httpx.get(
            f"{URL}/api/observability/trace/{trace_id}", headers={"Authorization": f"Bearer {tok}"}, timeout=30
        )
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
        if sid in seen:  # one span sent twice (live, then again after the run) counts once
            continue
        seen.add(sid)
        keep.append(
            {
                "name": s.get("name") or "",
                "span_id": sid,
                "parent": s.get("parent_id"),
                "status": s.get("status_code", s.get("status")),
                "message": s.get("status_message"),
                "input_tokens": _int(s.get("input_tokens")),
                "output_tokens": _int(s.get("output_tokens")),
                "model": s.get("model"),
            }
        )
    errors = [s for s in keep if _is_error(s["status"])]
    names: dict[str, int] = {}
    for s in keep:
        n = s["name"].split(" line ")[0]
        names[n] = names.get(n, 0) + 1
    models = sorted({s["model"] for s in keep if s["model"]})
    return {
        "spans": len(keep),
        "error_spans": len(errors),
        "error_examples": [{"name": s["name"], "reason": s["message"]} for s in errors[:12]],
        "boots": [s["name"] for s in keep if s["name"].startswith("worker boot")],
        "span_names": dict(sorted(names.items(), key=lambda kv: -kv[1])[:25]),
        "tokens": {"input": sum(s["input_tokens"] for s in keep), "output": sum(s["output_tokens"] for s in keep)},
        "models": models,
        "latency_ms": tr.get("latency_ms"),
        "session": tr.get("project_session_id"),
    }


# --- what Nasiko's own router and gateway recorded for one trace -------------------------------
ROUTER_SPAN = "gen_ai.chat"  # the LLM router's span for a call it served (llm-router/src/handlers/chat.rs)


def _raw_id(enc: str | None) -> str | None:
    """Nasiko's API encodes span ids as base64 of 'Span:<hex>'."""
    if not enc:
        return None
    try:
        return base64.b64decode(enc + "=" * (-len(enc) % 4)).decode().split(":", 1)[-1]
    except ValueError:  # not encoded: the id as it is
        return enc


def _epoch(iso: str | None) -> float | None:
    if not iso:
        return None
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def span_detail(trace_id: str, span_id: str, tok: str) -> dict:
    """One span's details. {} only when Nasiko says it has no such span; any other failure stops the
    read, so a price that could not be read is never counted as no price."""
    r = httpx.get(
        f"{URL}/api/observability/span/{trace_id}/{span_id}", headers={"Authorization": f"Bearer {tok}"}, timeout=30
    )
    if r.status_code == 404:
        return {}
    r.raise_for_status()
    return (r.json().get("data") or {}).get("span") or {}


def _agg(calls: list[dict]) -> dict:
    priced = [c["cost_usd"] for c in calls if c.get("cost_usd") is not None]
    return {
        "calls": len(calls),
        "input_tokens": sum(c["input_tokens"] for c in calls),
        "output_tokens": sum(c["output_tokens"] for c in calls),
        "cost_usd": round(sum(priced), 6),
        "unpriced_calls": len(calls) - len(priced),
    }


def _phases(items: list[dict], kills: list[float], boots: list[str], agg: Callable[[list[dict]], object]) -> dict:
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
    agents = [
        (_epoch(x.get("start_time")), _epoch(x.get("end_time")), re.sub(r" line \d+$", "", x["name"][6:]))
        for x in lookup.values()
        if (x.get("name") or "").startswith("agent ")
    ]

    def agent(s: dict) -> str | None:
        t = _epoch(s.get("start_time"))
        inside = [(b - a, n) for a, b, n in agents if t is not None and a is not None and b is not None and a <= t <= b]
        return min(inside)[1] if inside else None

    calls, gateway, routes = [], [], {}
    for s in lookup.values():
        if s.get("name") == ROUTER_SPAN:
            d = span_detail(trace_id, s["span_id"], tok)
            calls.append(
                {
                    "start": _epoch(s.get("start_time")),
                    "boot": boot(s),
                    "agent": agent(s),
                    "model": s.get("model"),
                    "provider": s.get("provider"),
                    "input_tokens": _int(s.get("input_tokens")),
                    "output_tokens": _int(s.get("output_tokens")),
                    "cost_usd": ((d.get("cost_summary") or {}).get("total") or {}).get("cost"),
                }
            )
        elif s.get("name") == "request":
            a = span_detail(trace_id, s["span_id"], tok).get("attributes") or {}
            route = (a.get("http") or {}).get("route") if isinstance(a.get("http"), dict) else a.get("http.route")
            routes[route or "?"] = routes.get(route or "?", 0) + 1
            if route == "POST /api/mcp":
                gateway.append({"start": _epoch(s.get("start_time")), "boot": boot(s)})
    starts = [c["start"] for c in calls if c["start"]]
    return {
        "router": {
            **_phases(calls, kills, boots, _agg),
            "models": sorted({f"{c['provider']}/{c['model']}" for c in calls if c["model"]}),
            "window": [min(starts), max(starts)] if starts else None,
            "calls_with_usage": sum(1 for c in calls if c["input_tokens"] or c["output_tokens"]),
            "by_agent": {
                a: _phases([c for c in calls if (c["agent"] or "no agent") == a], kills, boots, _agg)
                for a in sorted({c["agent"] or "no agent" for c in calls})
            }
            if calls
            else {},
        },
        "gateway_requests": _phases(gateway, kills, boots, lambda xs: len(xs)),
        "server_requests": routes,
    }


def cost_confidence(tok: str, agent: str, start: float, end: float) -> dict:
    """Whether Nasiko's price for the agent's calls in [start, end] is an estimate: its FinOps
    dashboard sums the cost of calls priced from inferred rates (a model with no price row, such as
    a custom provider's) as estimated_cost. The window is the agent's, so a run alongside another
    one of the same agent would share it."""
    iso = lambda t: datetime.fromtimestamp(t, timezone.utc).isoformat()  # noqa: E731
    r = httpx.get(
        f"{URL}/api/observability/finops/dashboard",
        headers={"Authorization": f"Bearer {tok}"},
        timeout=60,
        params={"agent_id": agent, "start_time": iso(start), "end_time": iso(end)},
    )
    if r.status_code != 200:
        return {"http_status": r.status_code}
    sm = (r.json().get("data") or {}).get("summary") or {}
    if not sm.get("total_operations"):  # not known is not the same as free of estimates
        return {"unknown": "this account sees no costs of the agent in that time"}
    return {
        "agent_cost_usd": sm.get("total_cost"),
        "estimated_usd": sm.get("estimated_cost"),
        "unpriced_calls": sm.get("unpriced_calls"),
        "operations": sm.get("total_operations"),
        "cost_estimated": bool(sm.get("estimated_cost")) or bool(sm.get("unpriced_calls")),
    }


def _is_error(st: object) -> bool:
    if isinstance(st, dict):
        st = st.get("code", st.get("status_code"))
    return str(st).lower() in ("2", "error", "status_code_error")


def _int(v: float | str | dict | None) -> int:
    n = v.get("intValue", v.get("int_value", 0)) if isinstance(v, dict) else v
    try:
        return int(float(str(n or 0)))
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
    if windows:  # whether those prices are Nasiko's estimates
        aid = json.loads(LLM_FILE.read_text())["agent_id"] if LLM_FILE.exists() else agent_id(tok)
        out["router_cost"] = cost_confidence(tok, aid, min(w[0] for w in windows) - 5, max(w[1] for w in windows) + 300)
    out["kills"] = kills
    out["commit"] = res.get("commit")  # the commit that ran, from the run's own result
    (config.RUNS / run / "nasiko.json").write_text(json.dumps(out, indent=1, default=str))
    return out


# --- Nasiko as a witness to the trace file ------------------------------------------------------
# Spans that are Nasiko's own or the run's frame, not trace.jsonl records.
OWN_SPANS = ("request", "gen_ai.chat", "worker boot", "purchase_run")


SAVED = "nasiko-spans.json"  # Nasiko's span list for a run, kept with its records (save_spans)


def _spans_from_nasiko(run: str, insts: list[str], here: set, tok: str | None, wait_s: float) -> dict:
    """{span id: span name} as Nasiko holds them for the run's trace, or {"why": ...}."""
    tok, t0 = tok or token(), time.time()
    while True:  # Nasiko indexes spans a few seconds after they arrive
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
    r = json.loads((config.RUNS / run / "result.json").read_text())
    insts = r.get("instances") or []
    here = {t["hash"][:16] for t in trace.read(run) if t.get("hash")}
    got = _spans_from_nasiko(run, insts, here, tok, 30) if insts else {"why": "no instance"}
    if got.get("spans") is not None and len(got["spans"]) < len(here):
        got["incomplete"] = f"{len(got['spans'])} spans for {len(here)} records after the wait"
    out = {
        "source": "Nasiko's trace API (span id and name of every span in the run's trace)",
        "trace_id": trace.trace_id(insts[0]) if insts else None,
        **got,
    }
    (config.RUNS / run / SAVED).write_text(json.dumps(out, indent=0, sort_keys=True))
    return out


def witness(run: str, tok: str | None = None, wait_s: float = 60, saved: bool = False) -> dict:
    """Compare trace.jsonl with the copy Nasiko kept. Each record went to Nasiko as it was written
    (and again after the run), with the start of its hash as the span id: a record edited or added
    here is missing from Nasiko, and a record removed here is still in Nasiko. Rewriting the hash
    chain and result.json together does not hide either. ok is None when Nasiko has no copy, or the
    run is from before span ids were hashes."""
    from . import replay

    r = json.loads((config.RUNS / run / "result.json").read_text())
    insts = r.get("instances") or []
    if not insts:
        return {"ok": None, "why": "the run has no workflow instance"}
    recs = [t for t in trace.read(run) if t.get("hash")]
    here = {t["hash"][:16] for t in recs}
    if saved:  # the span list kept with the run's records (save_spans), not Nasiko itself
        f = config.RUNS / run / SAVED
        got: dict = json.loads(f.read_text()) if f.exists() else {"why": f"no {SAVED} kept for this run"}
    else:
        got = _spans_from_nasiko(run, insts, here, tok, wait_s)
    if "spans" not in got:
        return {"ok": None, "why": got.get("why")}
    spans = got["spans"]
    if not here & set(spans):
        return {
            "ok": None,
            "why": "this run's spans in Nasiko are not keyed by record hash (recorded before the witness)",
        }
    not_in_nasiko = [
        f"{t['kind']} {t['name']}" + (f" line {t['line']}" if t.get("line") else "")
        for t in recs
        if t["hash"][:16] not in spans
    ]
    gone_here = [n for sid, n in spans.items() if sid not in here and not n.startswith(OWN_SPANS)]
    cut = len(replay.chain(run).get("cut_by_kill") or [])  # a line a kill cut short has no hash to match
    ok = not not_in_nasiko and len(gone_here) <= cut
    return {
        "ok": ok,
        "records": len(recs),
        "in_nasiko": len(here & set(spans)),
        "not_in_nasiko": not_in_nasiko[:20],
        "n_not_in_nasiko": len(not_in_nasiko),
        "gone_here": gone_here[:20],
        "n_gone_here": len(gone_here),
        "cut_by_kill": cut,
        **({"incomplete": got["incomplete"]} if got.get("incomplete") else {}),
    }


def _show(run: str) -> None:
    o = record(run)
    keep = ("trace_id", "http_status", "spans", "error_spans", "boots")
    print(json.dumps({i: {k: v for k, v in e.items() if k in keep} for i, e in o["runs"].items()}, indent=1))
    print(f"run by commit {o.get('commit') or 'not recorded'}, read by {code_version()['commit']}")
    for e in o["runs"].values():
        if router := (e.get("nasiko_recorded") or {}).get("router"):
            all_, known = router["all"], router["calls_with_usage"]
            print(f"cost USD {all_['cost_usd']}: usage known for {known} of {all_['calls']} model calls")
    for i, e in o["runs"].items():  # the same trace in Nasiko's own web UI
        print(f"{URL}/sessions/{i}?trace={e['trace_id']}")


def main(argv: list[str]) -> int:
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0 if argv else 2
    if argv[0] in ("setup", "user"):
        from . import nasiko_setup

        if argv[0] == "user":
            print(f"Nasiko user {nasiko_setup.USER_NAME}: {nasiko_setup.make_user()}")
            return 0
        return nasiko_setup.main(argv[1:])
    if argv[0] == "spans":
        tok = token()  # one login for all of them: Nasiko limits logins
        for r in [run_name.checked(x) for x in argv[1:]]:
            got = save_spans(r, tok)
            print(r, len(got.get("spans") or {}), got.get("why") or "")
        return 0
    for r in [run_name.checked(x) for x in argv]:
        _show(r)
    return 0


if __name__ == "__main__":
    from lookagain import nasiko  # the module nasiko_setup imports, not a second copy of it

    try:
        sys.exit(nasiko.main(sys.argv[1:]))
    except run_name.BadRunName as e:
        sys.exit(str(e))
    except httpx.HTTPError as e:
        sys.exit(f"Nasiko at {URL} did not answer as expected ({error_code(e)}). Start it with scripts/nasiko.sh.")
