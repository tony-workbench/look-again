"""Sums over one run's own trace: model tokens and time by action, and how the run's time was spent."""

from __future__ import annotations

from . import trace

ACTIONS = {
    "match_lines": "pick offers (line matcher)",
    "read_ack": "read an acknowledgement (acknowledgement reader)",
    "read_status": "read a supplier's status (status reader)",
    "read_open": "read what an acknowledgement still asks (question reader)",
    "ask_card": "write a card (card writer)",
}
_COUNTS = (
    "calls",
    "input",
    "output",
    "calls_without_usage",
    "rate_limited",
    "lines",
    "stand_in",
    "total_ms",
    "longest_ms",
)
_PARTS = ("cached", "thinking")  # None until a service says how many: 0 would be a claim


def _add(a: dict, t: dict) -> None:
    """One model record into its action's sums."""
    a["calls"] += 1
    a["input"] += t.get("input_tokens") or 0
    a["output"] += t.get("output_tokens") or 0
    for part in _PARTS:
        if t.get(f"{part}_tokens") is not None:
            a[part] = (a[part] or 0) + t[f"{part}_tokens"]
    # records from before requests were counted: a real model's call with no token count
    none_given = 1 if t.get("provider") and t.get("input_tokens") is None else 0
    a["calls_without_usage"] += t.get("calls_without_usage", none_given)
    a["lines"] += len(t.get("lines") or []) or (1 if t.get("line") else 0)
    a["stand_in"] += 1 if t.get("fallback") else 0
    a["total_ms"] += t.get("ms") or 0
    a["longest_ms"] = max(a["longest_ms"], t.get("ms") or 0)


def token_use(run_id: str) -> dict:
    """The run's model tokens by action, from its own trace: calls, input and output tokens (and the
    cached and thinking part of them, where the service says), calls that came back without a count,
    calls the service refused as too many (429), the lines each action covered and the tokens per
    line, the time in all and the longest call, and the total against the run's budget."""
    from .safety import MAX_TOKENS_PER_RUN

    by: dict[str, dict] = {}
    limited: dict[str, int] = {}
    for t in trace.read(run_id):
        if t["kind"] == "model_request" and t.get("http_status") == 429:
            limited[t["name"]] = limited.get(t["name"], 0) + 1
        if t["kind"] == "model":
            new = {
                "action": ACTIONS.get(t["name"], t["name"]),
                **dict.fromkeys(_COUNTS, 0),
                **dict.fromkeys(_PARTS),
                "total_ms": 0,
                "longest_ms": 0,
            }
            _add(by.setdefault(t["name"], new), t)
    for name, a in by.items():
        a["rate_limited"] = limited.get(name, 0)
        a["total"] = a["input"] + a["output"]
        a["per_line"] = round(a["total"] / a["lines"]) if a["lines"] else None
        a["total_ms"], a["longest_ms"] = round(a["total_ms"]), round(a["longest_ms"])
    total = sum(a["total"] for a in by.values())
    parts = {k: [a[k] for a in by.values() if a[k] is not None] for k in _PARTS}
    return {
        "by_action": by,
        "total": total,
        "budget": MAX_TOKENS_PER_RUN,
        "budget_used": round(total / MAX_TOKENS_PER_RUN, 3) if MAX_TOKENS_PER_RUN else None,
        **{k: sum(v) if v else None for k, v in parts.items()},
        **{k: sum(a[k] for a in by.values()) for k in ("calls_without_usage", "rate_limited")},
    }


def _one_after_another(steps: list[tuple[float, float]]) -> int:
    """The longest chain of steps in which each one starts after the one before it ended."""
    n, free_at = 0, float("-inf")
    for start, end in sorted(steps, key=lambda s: s[1]):
        if start >= free_at:
            n, free_at = n + 1, end
    return n


def run_shape(run_id: str) -> dict:
    """How a run's time was spent: seconds before the first model call, model calls and requests, seconds
    with at least one model call open, and how many outside calls had to come one after another."""
    spans = [
        (t["ts"] - (t.get("ms") or 0) / 1000, t["ts"], t["kind"])
        for t in trace.read(run_id)
        if t["kind"] in ("tool", "relate", "model")
    ]
    if not spans:
        return {"seconds": 0.0, "before_first_model_s": None, "model_calls": 0, "model_s": 0.0, "steps_in_a_row": 0}
    began, model = min(s[0] for s in spans), sorted((s, e) for s, e, kind in spans if kind == "model")
    busy, until = 0.0, float("-inf")
    for s, e in model:
        busy, until = busy + max(0.0, e - max(s, until)), max(until, e)
    return {
        "seconds": round(max(s[1] for s in spans) - began, 1),
        "before_first_model_s": round(model[0][0] - began, 1) if model else None,
        "model_calls": len(model),
        "model_s": round(busy, 1),
        "steps_in_a_row": _one_after_another([(s, e) for s, e, _ in spans]),
    }
