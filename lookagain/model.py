"""The model has five jobs only, each a task for one of the four agents of a CrewAI crew (crew.py):
match BOM lines to offers (with a one-line reason per line), write the card when a line changed,
write the card when a part will arrive late, read irregular acknowledgements, and say what a supplier's
status text means for a part.
It has no ordering tool. Orders, the options on a card and every price used for a check
come from code; the model words the card and must quote a price that is in the note. A number
on a card or in a match reason must come from structured data (a field's value, our own records,
code's options): a supplier's text field adds only the numbers of its label, never one written
after it (text_numbers.data_numbers).

The words sent are in prompts.py, the checks on the answers in model_checks.py, the services in
model_routes.py and claude_program.py. Which one answers (LA_MODEL names the model; LA_MODEL_MATCH, _READ_ACK,
_ASK_CARD, _REPLAN and _READ_STATUS name another one for one job):
  gemini-*   Google's Gemini API (GEMINI_API_KEY)
  gemini-*   with LA_MODEL_VIA=fal: the same model through fal.ai (FAL_KEY)
  any        with LA_MODEL_VIA=nasiko: Nasiko's LLM router, as the look-again agent; the call carries a
             traceparent naming the Dapr instance's trace, so Nasiko's own span sits in that trace
  claude-*   Anthropic's Messages API (ANTHROPIC_API_KEY)
  claude-*   with LA_MODEL_VIA=claude-cli: the `claude` program signed in on this computer, no key
  empty, or stand-in: a deterministic stand-in; its tokens are null, never estimated
A model that is asked for but has no key is an error that names the variable.

An answer that does not pass its check is asked for once more (LA_MODEL_RETRIES), and told what was
wrong. A call that failed is tried again only when that can help (too slow, too many calls, the
service down), after 2 s, then 5 s; a wrong key or an empty account ends it at once. After that the
plain rule's answer is used and the record says `fallback: true` and why. In a purchase run an empty account or a
used-up subscription presses Stop instead, and the question is asked again after Resume (activities_base.ask_model).
"""

from __future__ import annotations

import functools
import json
import re
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar

from . import claude_program, lifecycle, model_routes, prompts, run_clock, settings
from .log import log
from .model_checks import (
    Check,
    MatchAnswer,
    Refusal,
    card_check,
    card_numbers,
    late_numbers,
    open_check,
    price_check,
    status_check,
)
from .model_routes import Reply
from .prompts import JobName
from .redact import redact
from .text_numbers import known_packaging, numbers, supplier_text, written_numbers

__all__ = [
    "ask_card",
    "match_lines",
    "read_ack",
    "read_open",
    "read_status",
    "replan_card",
    "supplier_text",
    "written_numbers",
]

RETRIES = settings.whole("LA_MODEL_RETRIES")  # one more try before the stand-in answers
WAITS = (2.0, 5.0)  # seconds before the second try and before every later one, after a failed call
RATE_WAITS = (5.0, 15.0, 30.0, 60.0)  # after "too many calls": nothing is wrong with the question, so it waits longer
STRICT = False  # an exam sets this: a missing key or an empty account stops it instead of scoring the stand-in
MAX_NOTE_CHARS = 6000  # a longer acknowledgement note is not sent: a person reads it

STAND_IN = "stand-in"
NOT_CLEAR = (
    "It is not clear from the supplier's status whether this part is still made: look at the supplier's page before "
    "you decide."
)
NO_DATE = "no delivery date given"  # what a supplier's lead time of 0 weeks means
Answered = Reply | tuple[str, int | None, int | None]  # a test's stand-in may give the short form
_JOB_SETTING: dict[JobName, str] = {
    "match": "LA_MODEL_MATCH",
    "read_ack": "LA_MODEL_READ_ACK",
    "ask_card": "LA_MODEL_ASK_CARD",
    "replan": "LA_MODEL_REPLAN",
    "read_status": "LA_MODEL_READ_STATUS",
    "read_open": "LA_MODEL_READ_OPEN",
}


class ModelUnavailable(RuntimeError):
    """The model service will not answer however often it is asked. `code` is BAD_KEY or OUT_OF_QUOTA."""

    def __init__(self, code: str, fix: str) -> None:
        self.usage: dict = {}  # of the task that met it: what was asked and refused before
        super().__init__(f"{code}: {fix}")
        self.code = code


# The routes, under the names tests and the attack checks put their own answers in.
_gemini, _fal, _nasiko, _anthropic = model_routes.gemini, model_routes.fal, model_routes.nasiko, model_routes.anthropic
_claude_cli = claude_program.claude_cli
_fal_key, _nasiko_token = model_routes.fal_key, model_routes.nasiko_token


def job_model(job: JobName) -> str | None:
    """The model set for this one job, or None when LA_MODEL answers it."""
    return settings.find(_JOB_SETTING[job])


def provider(name: str | None = None) -> str:
    """The service that answers for the model `name` (LA_MODEL when left out): gemini, fal, nasiko,
    anthropic, claude-cli or stand-in. A service that is asked for but not set up is a SettingError."""
    m = name or settings.text("LA_MODEL")
    via = settings.find("LA_MODEL_VIA")
    if not m or m == STAND_IN:
        return STAND_IN
    if via == "nasiko":
        return _needs(_nasiko_token(), "nasiko", m)
    if via == "fal":
        if not m.startswith("gemini"):
            raise settings.SettingError(f"LA_MODEL_VIA=fal serves gemini-* models, not {m!r}")
        return _needs(_fal_key(), "fal", m)
    if via == "claude-cli":
        if not m.startswith("claude"):
            raise settings.SettingError(f"LA_MODEL_VIA=claude-cli serves claude-* models, not {m!r}")
        return _needs(claude_program.find(), "claude-cli", m)
    if m.startswith("gemini"):
        return _needs(settings.find("GEMINI_API_KEY"), "gemini", m)
    if m.startswith("claude"):
        return _needs(settings.find("ANTHROPIC_API_KEY"), "anthropic", m)
    raise settings.SettingError(f"LA_MODEL must be a gemini-* or claude-* model, or stand-in, not {m!r}")


def _needs(key: str | None, route: str, name: str) -> str:
    if key:
        return route
    raise settings.SettingError(
        f"{name} through {route} needs {model_routes.KEYS[route]}; set it, or unset LA_MODEL to run without a model"
    )


def real() -> bool:
    """Whether a real model answers any job, LA_MODEL's or one named for a single job."""
    return any(service != STAND_IN for service in check_settings().values())


def check_settings() -> dict[str, str]:
    """The service behind each job, so a missing key is reported at the start of a run."""
    return {job: provider(job_model(job)) for job in _JOB_SETTING}


def models() -> dict[JobName, str]:
    """The model behind each job, by name."""
    return {job: job_model(job) or settings.text("LA_MODEL") or STAND_IN for job in _JOB_SETTING}


def _parse(text: str) -> object:
    try:
        return json.loads(text[text.find("{") : text.rfind("}") + 1])
    except (ValueError, RecursionError):  # not JSON, or nested without end
        return None


class _Calls:
    """The requests one task makes to the service: each is kept with its own time, tokens and result."""

    def __init__(self, route: str, ask: Callable[..., Answered], name: str) -> None:
        self.route, self.ask, self.name = route, ask, name
        self.rows: list[dict] = []
        self.last_text = ""
        self.hold = model_routes.HOLD.get()  # taken here: the crew may send from another thread
        self.sent_hash: str | None = None
        self.waited_ms = 0.0

    def send(self, prompt: str) -> tuple[str, int | None, int | None]:
        self.sent_hash = prompts.sent_hash(prompt)
        if self.hold:
            self.hold()  # Stop may have been pressed since the task began, or while it waited for its next try
        t, row = time.monotonic(), {"started": time.time(), "request": len(self.rows) + 1, "model": self.name}
        self.rows.append(row)
        if self.waited_ms:
            row["waited_ms"], self.waited_ms = round(self.waited_ms), 0.0
        try:
            with model_routes.holding(self.hold):
                raw = self.ask(prompt)
            reply = raw if isinstance(raw, Reply) else Reply(*raw)
        except Exception as e:
            why = model_routes.failure(e, self.route)
            row.update(status=f"error:{type(e).__name__}", ms=(time.monotonic() - t) * 1000)
            if why:
                row.update(category=why.category, http_status=why.status)
            raise
        self.last_text = reply.text
        row.update(
            status="ok",
            ms=(time.monotonic() - t) * 1000,
            input_tokens=reply.input_tokens,
            output_tokens=reply.output_tokens,
            cached_tokens=reply.cached_tokens,
            thinking_tokens=reply.thinking_tokens,
            answered_by=reply.model,
            finish=reply.finish,
        )
        return reply.text, reply.input_tokens, reply.output_tokens

    def total(self, field: str) -> int | None:
        """The sum over the requests that have a count, or None when none has."""
        known = [r[field] for r in self.rows if r.get(field) is not None]
        return sum(known) if known else None

    def usage(self) -> dict:
        answered = [r for r in self.rows if r["status"] == "ok"]
        by = next((r["answered_by"] for r in reversed(answered) if r["answered_by"]), None)
        out = {
            **{f: self.total(f) for f in ("input_tokens", "output_tokens", "cached_tokens", "thinking_tokens")},
            "calls_without_usage": sum(1 for r in answered if not r["input_tokens"] or not r["output_tokens"]),
            "prompt_sha256": self.sent_hash,
            "answered_by": by,
            "requests": self.rows,
        }
        if by and not _same_model(self.name, by):
            log("other_model_answered", "warning", asked=self.name, answered=by)
            out["model_mismatch"] = True
        return out


def _same_model(asked: str, answered: str) -> bool:
    """Services add a maker ("google/") or a date to the name, so one name inside the other is the same model."""
    if " + " in answered:  # more than one answered
        return False
    a, b = asked.split("/")[-1], answered.split("/")[-1]
    return a in b or b in a


def _empty_answer(e: Exception) -> bool:
    """CrewAI's error for an answer with nothing in it."""
    return "Empty" in type(e).__name__ or type(e).__module__.startswith("crewai")


_earlier: ContextVar[dict | None] = ContextVar("earlier", default=None)


@contextmanager
def going_on(earlier: dict) -> Iterator[None]:
    """For an exam: a call that failed ends the task at once with `error`, and the exam asks again with the
    usage it got (`earlier`; empty the first time). So a question has 1 + LA_MODEL_RETRIES looks, however
    often the service fails between them, and an answer that was refused stays refused."""
    token = _earlier.set(earlier)
    try:
        yield
    finally:
        _earlier.reset(token)


class _Task:
    """One job asked of a real model until an answer passes its check or the tries are used up."""

    def __init__(self, job: JobName, calls: _Calls, check: Check, earlier: dict | None = None) -> None:
        self.earlier = earlier
        self.job: JobName = job
        self.calls, self.check = calls, check
        self.who: dict = {}
        self.rejected: list[dict] = []
        self.failed: tuple[str, model_routes.Failure] | None = None  # the last call, when it gave no answer
        self.tries = 0
        self.with_tools = True

    def run(self, prompt: str) -> dict | None:
        now = self._take_up(prompt)
        for k in range(1 + RETRIES - len(self.rejected)):
            if self.failed:
                self._wait(WAITS[min(k, len(WAITS)) - 1])
            text = self._ask_until_free(now)
            if self.failed and self.failed[1].category == "rate":
                return None
            if self.failed and (self.earlier is not None or self.failed[1].category not in model_routes.RETRY):
                return None
            if text is None:
                continue
            answer = _parse(text)
            t = time.monotonic()
            bad = self._refusal(answer, text)
            if self.calls.rows:
                self.calls.rows[-1]["check_ms"] = round((time.monotonic() - t) * 1000, 2)
            if bad is None and isinstance(answer, dict):
                return answer
            if bad:
                self._reject(bad, text)
                now = prompts.again(bad.prompt or prompt, bad.why)
        return None

    def _wait(self, seconds: float) -> None:
        time.sleep(seconds)
        self.calls.waited_ms += seconds * 1000

    def _ask_until_free(self, prompt: str) -> str | None:
        """One try. "Too many calls" does not use it up: the question goes out again after longer and longer waits,
        and only then does the plain rule answer. An exam has waits of its own."""
        self.tries += 1
        text = self._ask(prompt)
        for wait in RATE_WAITS if self.earlier is None else ():
            if not self.failed or self.failed[1].category != "rate":
                break
            self._wait(max(wait, self.failed[1].after_s or 0))
            self.tries += 1
            text = self._ask(prompt)
        return text

    def _take_up(self, prompt: str) -> str:
        """The prompt to go on with after the earlier tries of this question. Their refused answers go
        through the check again, which also brings back the lines of a match batch that were right."""
        from . import crew

        now, before = prompt, self.earlier or {}
        for r in before.get("rejected", []):
            if crew.ON and not r["answer"]:
                self.with_tools = False
            else:
                bad = self._refusal(_parse(r["answer"]), r["answer"])
                now = prompts.again((bad and bad.prompt) or prompt, r["detail"])
            self.rejected.append(r)
        self.calls.rows = [dict(r) for r in before.get("requests", [])]
        self.tries = before.get("attempts", 0)
        return now

    def _refusal(self, answer: object, text: str) -> Refusal | None:
        last = self.calls.rows[-1] if self.calls.rows else {}
        bad = (
            self.check(answer)
            if isinstance(answer, dict)
            else Refusal("not_json", "it was not JSON in the shape given")
        )
        if bad and last.get("finish") == "length":
            return Refusal("cut_off", "it was cut off at the length limit; be shorter", bad.prompt)
        return bad if text.strip() else Refusal("empty", "it was empty")

    def _reject(self, bad: Refusal, text: str) -> None:
        row: dict = {"why": bad.code, "detail": bad.why, "answer": text}
        if self.calls.rows and self.calls.rows[-1].get("finish") in model_routes.WITHHELD:
            row["withheld"] = True  # the service cut it off for its content; it is no answer of the model
        self.rejected.append(row)
        if self.calls.rows:
            self.calls.rows[-1]["refused"] = bad.code

    def _ask(self, prompt: str) -> str | None:
        """The answer's text, or None when the call failed (kept in self.failed)."""
        from . import crew  # the crew's agent for this task asks the same model (crew.py)

        self.failed = None
        try:
            if not crew.ON:
                return self.calls.send(prompt)[0]
            text, _, _, self.who = crew.ask(prompts.JOBS[self.job].agent, prompt, self.calls.send, self.with_tools)
            return text
        except Exception as e:
            why = model_routes.failure(e, self.calls.route)
            if why is None and not _empty_answer(e):
                raise  # a bug here, not the service: never hidden behind the stand-in
            if why is None:
                # The endpoint answers some notes written to steer a model with nothing at all when the
                # agent's tool instructions are in the prompt too; the same agent is then asked without its tool.
                self.with_tools = False
                self._reject(Refusal("empty", "it was empty"), "")
                return None
            self.failed = (type(e).__name__, why)
            text = getattr(getattr(e, "response", None), "text", "") or ""
            log(
                "model_call_failed", "warning", job=self.job, route=self.calls.route, error=type(e).__name__,
                category=why.category, status=why.status, fix=why.fix, said=redact(str(text)) or None,
            )  # fmt: skip
            if STRICT and why.category in ("key", "quota"):
                gone = ModelUnavailable("BAD_KEY" if why.category == "key" else "OUT_OF_QUOTA", why.fix)
                gone.usage = self.usage()
                raise gone from e
            return None

    def usage(self) -> dict:
        """What the tries used and why any were refused. `error` is there only when the last call itself
        gave no answer."""
        out = {**self.calls.usage(), "attempts": self.tries, **self.who}
        if self.rejected:
            out["rejected"] = self.rejected
        if self.failed:
            name, why = self.failed
            out |= {"error": name, "error_status": why.status, "error_category": why.category, "error_fix": why.fix}
        return out


def _route(service: str, name: str | None, job: JobName) -> Callable[..., Answered]:
    """The call for this job, bound here in the activity's thread: the crew may make it in another."""
    from . import trace
    from .safety import run_of

    ask = {
        "gemini": _gemini, "fal": _fal, "anthropic": _anthropic, "nasiko": _nasiko, "claude-cli": _claude_cli,
    }[service]  # fmt: skip
    run = run_of(trace.current_instance() or "")
    options: dict = {"model": name, "schema": prompts.JOBS[job].schema}
    if service == "nasiko":
        options["traceparent"] = trace.traceparent()

    def call(prompt: str) -> Answered:
        longest = model_routes.CALL_TIMEOUT_S + model_routes.ROUTER_EXTRA_S

        def left() -> float:  # looked at again when the call goes out: it may have waited for its place, or for Stop
            return run_clock.clamp(run, longest) if run else longest

        left()
        return functools.partial(ask, prompt, **options, timeout=left)()

    return call


def complete(job: JobName, prompt: str, fallback: dict, check: Check, name: str | None = None) -> tuple[dict, dict]:
    """Returns (answer, usage). usage holds tokens (null for the stand-in, or when the service sent no
    count), the model asked and the one that answered, the prompt's version and hashes, one row per
    request, and the characters of prompt and answer, counted on every call so approaches can be
    compared even without a real model. Characters are never converted to tokens. `name`: this model
    instead of the one set for the job."""
    name = name or job_model(job)
    service = provider(name) if name else provider()
    marks = {
        "prompt_chars": len(prompt),
        "prompt_version": prompts.PROMPT_VERSION,
        "prompt_hash": prompts.prompt_hash(job),
    }
    if service == STAND_IN:
        none = {"input_tokens": None, "output_tokens": None, "model": STAND_IN}
        return fallback, {**none, **marks, "answer_chars": len(json.dumps(fallback))}
    asked = name or settings.text("LA_MODEL")
    calls = _Calls(service, _route(service, name, job), asked)
    task = _Task(job, calls, check, _earlier.get())
    answer = task.run(prompt)
    return answer if answer is not None else fallback, {
        **task.usage(),
        "model": asked,
        "provider": service,
        **marks,
        "answer_chars": len(calls.last_text),
        "fallback": answer is None,  # the job goes on with the plain rule's answer; the record says why
    }


def plain_reason(line: Mapping, offer: Mapping | None = None) -> str:
    """The reason code gives for a line's supplier, in place of the model's."""
    if offer is None:
        offer = (line.get("offers") or [line])[0]
    packed = known_packaging(offer["packaging"]) if offer.get("packaging") else "carton"
    if offer.get("stock") is not None and offer["stock"] < line["qty"]:
        return f"Covers {line['qty']} pcs soonest of the approved offers; {packed}."
    return f"Authorized stock covers {line['qty']} pcs; {packed}."


def match_lines(lines: Sequence[Mapping], name: str | None = None) -> tuple[dict, dict]:
    """One reason and one supplier per line. A line whose answer fails its check is asked for again on
    its own; if that fails too, only that line gets the plain reason (`fallback_lines`). `name`: see complete."""
    from . import rules  # lazy: rules loads Rulegate

    weeks = rules.RULESET["limits"]["need_within_weeks"]

    def prompt_for(some: Sequence[Mapping]) -> str:
        data = [
            {
                **{k: v for k, v in x.items() if k not in ("mpn", "offers")},
                "offers": [_known_words({k: supplier_text(v) for k, v in o.items()}) for o in x.get("offers") or []],
            }
            for x in some
        ]
        return prompts.build("match", data, weeks=weeks)

    plain = {x["line"]: {"line": x["line"], "dist": "dk", "why": plain_reason(x)} for x in lines}
    got = MatchAnswer(lines, weeks, prompt_for)
    _, usage = complete("match", prompt_for(lines), {"lines": list(plain.values())}, got.check, name)
    if usage.get("fallback") and got.kept:
        usage = {**usage, "fallback": False, "fallback_lines": [n for n in plain if n not in got.kept]}
    return {"lines": [got.kept.get(n, row) for n, row in plain.items()]}, usage


def _card_options(options: Sequence[Mapping]) -> list[dict]:
    return [{"id": o["id"], "text": o["text"]} for o in options]


FACTS = ("dist", "unit_price", "stock", "lead_weeks", "moq", "confirmed_by")  # of an offer, for the card writer


def _known_words(record: Mapping) -> dict:
    """An offer or an approval with its packaging in trade words only, never the supplier's own text."""
    return {**record, "packaging": known_packaging(record["packaging"])} if record.get("packaging") else {**record}


def _facts_now(offer: Mapping) -> dict:
    """What the card writer is told of the offer now: numbers, and of the supplier's text only words we know."""
    now = {k: offer[k] for k in FACTS if k in offer}
    if not now.get("lead_weeks", 1):
        now["lead_weeks"] = NO_DATE
    if offer.get("packaging"):
        now["packaging"] = known_packaging(offer["packaging"])
    life = lifecycle.of(offer)
    return now | ({"status": life.shown} if life else {})


def _with_status(answer: dict, offer: Mapping) -> dict:
    """The card with the part's status on it whenever that is not plainly normal, also when the model left it out."""
    life = lifecycle.of(offer)
    if life is None or life.kind == "normal":
        return answer
    if life.kind == "unknown":
        return {**answer, "note": " ".join(x for x in (answer.get("note"), NOT_CLEAR) if x)}
    said = f"{answer['title']} {answer.get('note') or ''}"
    if re.search(rf"\bstatus(?: is|:)? {re.escape(life.shown)}(?!\w)", said, re.I):
        return answer
    line = f"The supplier's status for this part: {life.shown}."
    return {**answer, "note": " ".join(x for x in (answer.get("note"), line) if x)}


def _with_facts(answer: dict, need: int, receipt: Mapping, offer: Mapping) -> dict:
    """The card with the numbers the manager decides on, also when the model left one out: the pieces needed and in
    stock and the lead time when stock is short, both prices when the price moved, a minimum order above the need."""
    said = re.sub(r"\bline \d+", "", f"{answer['title']} {answer.get('note') or ''}", flags=re.I)
    known, weeks = numbers(said), offer.get("lead_weeks")
    lines = []

    def missing(*values: float) -> bool:
        return any(not any(abs(abs(g) - v) <= max(1e-9, 1e-4 * v) for g in known) for v in values)

    if need > offer["stock"]:
        if missing(need, offer["stock"]):
            lines.append(f"{need} needed, {offer['stock']} in stock.")
        if weeks and not re.search(rf"(?<![\d.,]){re.escape(f'{weeks:g}')}(?:\.0)?[ -]?(?:weeks?|wks?)\b", said, re.I):
            life = lifecycle.of(offer)
            coming = life is None or life.kind in ("normal", "nrnd")  # else the rest may never arrive
            time = f"{weeks:g} week{'' if weeks == 1 else 's'}"
            lines.append(f"Lead time {time}." if coming else f"The supplier gives a lead time of {time}.")
    if offer["unit_price"] != receipt["unit_price"] and missing(receipt["unit_price"], offer["unit_price"]):
        lines.append(f"Approved at USD {receipt['unit_price']}, now USD {offer['unit_price']}.")
    if (offer.get("moq") or 1) > need and missing(need, offer["moq"]):
        told = any(x.startswith(f"{need} needed") for x in lines)
        lines.append(f"Minimum order {offer['moq']}" + ("." if told else f", {need} needed."))
    return {**answer, "note": " ".join(x for x in (answer.get("note"), *lines) if x)} if lines else answer


def ask_card(
    line: Mapping, receipt: Mapping, offer: Mapping, options: Sequence[Mapping], history: Mapping | None = None
) -> tuple[dict, dict]:
    """The manager's card for a line that changed after its approval. history None: the line's earlier
    records could not be read."""
    from . import rules  # lazy: rules loads Rulegate

    now, approved, life = _facts_now(offer), _known_words(receipt), lifecycle.of(offer)
    need = receipt.get("need") or line["qty"]
    short, least = need - offer["stock"], offer.get("moq") or 1
    what = []
    if least > need:
        what.append(f"the minimum order is {least} (need {need}, stock {offer['stock']})")
    elif short > 0:
        later = f"lead time {offer['lead_weeks']} weeks" if offer["lead_weeks"] else NO_DATE
        what.append(f"stock fell to {offer['stock']} (need {need}), {later}")
    if offer["unit_price"] > receipt["unit_price"] * (1 + receipt["ppv"]) + rules.PRICE_EPS:
        what.append(f"price rose from USD {receipt['unit_price']} to USD {offer['unit_price']}")
    if life and life.kind == "ended":
        what.append(f"part status: {life.shown}")
    plain = {
        "title": f"Line {line['line']} {line['mpn']}: " + "; ".join(what or ["changed"]),
        "options": _card_options(options),
        "note": f"{short} pcs short" if short > 0 else "",
    }
    data = {"line": line, "approved": approved, "now": now, "options": options, "history": history}
    dates = [abs(x) for x in numbers(life.shown)] if life else []
    check = card_check(options, [*card_numbers(line, approved, now, options, history), *dates])
    answer, usage = complete("ask_card", prompts.build("ask_card", data), plain, check)
    # The model words the title and note; the options the manager picks from stay exactly as code wrote them.
    return {**_with_status(_with_facts(answer, need, receipt, offer), offer), "options": plain["options"]}, usage


def replan_card(line: Mapping, delivery: Mapping, options: Sequence[Mapping]) -> tuple[dict, dict]:
    """The card writer's card for a part that will arrive after production starts (rule 9)."""
    plain = {
        "title": f"Line {line['line']} {line['part']}: arrives in week {delivery['eta_week']}, "
        f"production starts in week {delivery['start_week']}",
        "options": _card_options(options),
        "note": f"{delivery['still_to_come']} of {delivery['ordered']} pcs still to come",
    }
    data = {"line": line, "delivery": delivery, "options": options}
    check = card_check(options, late_numbers(line, delivery, options))
    answer, usage = complete("replan", prompts.build("replan", data), plain, check)
    return {**answer, "options": plain["options"]}, usage


def read_status(text: str) -> tuple[dict, dict]:
    """What a supplier's status text says about the part, in one of five values, with the last order date
    (lifecycle.Status as data). Unknown when no model answers."""
    said = lifecycle.plain(text)
    none = {"status": "unknown", "words": "", "last_order": None, "date_words": None}
    answer, usage = complete(
        "read_status",
        prompts.build("read_status", json.dumps({"text": said}, ensure_ascii=False)),
        none,
        status_check(said),
    )
    return dict(lifecycle.checked(answer, said)._asdict()), usage


def read_open(note: str, qty: int | None = None, line: int | None = None) -> tuple[dict, dict]:
    """What an acknowledgement still asks or leaves to choose, in its own words (open_answers.settled decides on it).
    Nothing accepted, so still open, when no model answers."""
    none = {"accepted": None, "asks": [], "prices": []}
    data = json.dumps({"line": line, "quantity": qty, "note": note}, ensure_ascii=False)
    return complete("read_open", prompts.build("read_open", data), none, open_check(note))


_USD = re.compile(r"USD\s*(\d{1,3}(?:[ ,]\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)")  # "USD ." alone is no price


def read_ack(note: str, qty: int | None = None, line: int | None = None) -> tuple[dict, dict]:
    """The USD price per piece a supplier's note confirms, or None. A note over MAX_NOTE_CHARS is not
    sent: the plain rule's reading is marked as a guess, so a person looks."""
    m = _USD.search(note)
    plain = {"unit_price": float(re.sub(r"[ ,]", "", m.group(1))) if m else None, "work": None, "quotes": []}
    if len(note) > MAX_NOTE_CHARS:
        too_long = [{"why": "note_too_long", "detail": f"{len(note)} characters, at most {MAX_NOTE_CHARS} are sent"}]
        none = {"input_tokens": None, "output_tokens": None, "model": STAND_IN, "answer_chars": 0}
        return {"unit_price": plain["unit_price"]}, {**none, "fallback": True, "attempts": 0, "rejected": too_long}
    order = [f"Line: {line}"] if line else []
    order += [f"Quantity: {qty} pieces"] if qty else []
    prompt = prompts.build("read_ack", "\n".join([*order, f"Note: {note}"]))
    answer, usage = complete("read_ack", prompt, plain, price_check(note, qty))
    return {"unit_price": answer.get("unit_price")}, usage
