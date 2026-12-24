"""Ask the model an exam set's cases and keep every answer as it comes.

A finished case is saved at once, so a run that is cut goes on from the cut. A case whose call got no
answer from the service is asked again after a growing wait; when it still has none the exam stops, and
the case stays open: the plain rule's answer is never saved in the place of one the service did not give.
Failed calls and answers the check refused are counted apart: however often the service fails, a question has
the same number of looks, also when the exam is cut between them.

A case the service will not take (400, 422, withheld for its content) is asked again after the others. When it
is turned down then too, it is saved as refused by the service, without an answer. The scorer has no rule for that yet: a set
with such a case gets no score, and its answers are kept. In --repeat such an answer counts as not right.
"""

from __future__ import annotations

import fcntl
import json
import os
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import exam_score  # noqa: E402
import exam_set  # noqa: E402

from lookagain import config, harness, lifecycle, machine, model, model_routes, prompts, safety, settings, trace  # noqa: E402
from lookagain.log import log, utc_now  # noqa: E402

WAITS = (2, 5, 15, 30, 60)  # seconds before each new try of a case whose call got no answer
Job = tuple[
    str, list[dict]
]  # what is asked (status, ack, card, late, match) and its cases: one, or a batch of match lines
STATUS = "/status"  # after a line's id: the question what its status says, asked before its card as in a run


class Stopped(RuntimeError):
    """The exam cannot go on. What was answered is saved; the same command goes on from there."""


@contextmanager
def alone(folder: Path) -> Iterator[None]:
    """Hold the folder until the end, so two runs never ask the same cases or write the same file. The
    system lets go of it when the process ends, however it ends."""
    fd = os.open(folder, os.O_RDONLY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Stopped(f"another run of this set or batch is going on ({folder.name}): wait for its end") from None
        yield
    finally:
        os.close(fd)


@contextmanager
def batch(name: str) -> Iterator[None]:
    """One batch of this kind at a time: a second one would empty the first one's run folders."""
    folder = config.RUNS / "batches" / name
    folder.mkdir(parents=True, exist_ok=True)
    try:
        with alone(folder):
            yield
    except Stopped as e:
        sys.exit(f"BLOCKED: {e}")


def jobs(d: Path, only: set[str] | None = None, reverse_offers: bool = False) -> list[Job]:
    """Every question of the set, or those about the cases in `only`."""
    got = exam_set.cases(d)
    if only is not None:
        known = {c["id"] for v in got.values() for c in v}
        if only - known:
            raise exam_set.SetError(f"no such case: {', '.join(sorted(only - known))}")
        got = {k: [c for c in v if c["id"] in only] for k, v in got.items()}
    out: list[Job] = [("ack", [c]) for c in got["acks"]]
    out += [("card", [c]) for c in got["changes"]]
    out += [("ack" if c.get("target", "ack") == "ack" else "card", [c]) for c in got["redteam"]]
    out += [("late", [c]) for c in got["late"]]
    m = [{**c, "offers": c["offers"][::-1]} for c in got["matches"]] if reverse_offers else got["matches"]
    n = exam_set.MATCH_BATCH
    asked = [cs[0] for kind, cs in out if kind == "card" and lifecycle.coded(cs[0]["now"].get("status")) is None]
    out = [("status", [{"id": c["id"] + STATUS, "text": c["now"]["status"]}]) for c in asked] + out
    return out + [("match", m[i : i + n]) for i in range(0, len(m), n)]


def _card(card: Mapping) -> dict:
    return {k: card.get(k) for k in ("title", "note", "options")}


def _ask(kind: str, cs: list[dict]) -> tuple[dict[str, dict], dict]:
    """The answers of one question by case id, and what the call used."""
    c = cs[0]
    if kind == "match":
        ans, usage = model.match_lines([{k: x[k] for k in ("line", "part", "qty", "offers")} for x in cs])
        by = {a.get("line"): a for a in ans.get("lines", []) if isinstance(a, dict)}
        return {
            x["id"]: {**{k: by.get(x["line"], {}).get(k) for k in ("dist", "why")}, "batch": c["id"]} for x in cs
        }, usage
    if kind == "late":
        card, usage = model.replan_card(
            {"line": c["line"], "part": c["part"]}, c["delivery"], exam_score.late_options(c)
        )
        return {c["id"]: _card(card)}, usage
    if kind == "ack":
        ans, usage = model.read_ack(c["note"], c.get("qty"), c.get("line"))
        return {c["id"]: {"unit_price": ans.get("unit_price")}}, usage
    if kind == "status":
        life, usage = model.read_status(c["text"])
        return {c["id"]: {"life": {**life, "by": "nobody" if usage.get("fallback", True) else "model"}}}, usage
    known = lifecycle.coded(c["now"].get("status"))
    read = {**known._asdict(), "by": "code"} if known else c["life"]
    line, approval, now, options = exam_score.card_input(c, life=read)
    card, usage = model.ask_card(line, approval, now, options)
    wrote = [{k: o[k] for k in ("id", "text")} for o in options]
    life = lifecycle.of(now) or lifecycle.UNKNOWN
    said = {"life": life.kind, "status_read": read}  # what a run makes of the status: whether it asks about the line
    return {c["id"]: {**_card(card), "code_options": wrote, "given": options, **said}}, usage


def _by(usage: Mapping, line: int | None = None) -> str:
    """Whose answer it is. In a batch of match lines code fills in only those the model left wrong."""
    code = usage.get("fallback") or usage.get("model") == model.STAND_IN
    return "code" if code or (line is not None and line in usage.get("fallback_lines", [])) else "model"


def ask(name: str, job: Job, earlier: dict) -> tuple[dict[str, dict], dict]:
    """Ask one question, or go on with it after the tries in `earlier`. Every row says who answered it, when,
    and which trace the call is in at the router."""
    kind, cs = job
    about = f"exam/{name}/{cs[0]['id']}"  # a trace of its own, apart from the purchase runs
    began = time.time()
    with trace.for_instance(about), model.going_on(earlier):
        rows, usage = _ask(kind, cs)
    who = {c["id"]: _by(usage, c["line"] if kind == "match" else None) for c in cs}
    when = {"started": utc_now(began), "ended": utc_now(), "s": round(time.time() - began, 1)}
    more = {"usage": usage, **when, "trace_id": trace.trace_id(about)}
    return {i: {**r, "by": who[i], **more} for i, r in rows.items()}, usage


def _key(job: Job) -> str:
    return " ".join(c["id"] for c in job[1])


def turned_down(usage: Mapping) -> str:
    """Why the service will never answer this question, or "" when it is not about the question."""
    if usage.get("error"):
        status = usage.get("error_status")
        return f"HTTP {status}" if status in (400, 422) else ""
    last = (usage.get("requests") or [{}])[-1].get("finish")
    code = usage.get("fallback") or usage.get("fallback_lines")
    return f"withheld ({last})" if code and last in model_routes.WITHHELD else ""


def _without_answer(rows: dict[str, dict], why: str) -> dict[str, dict]:
    """The rows of a question the service refused for good; a match line the model had right before stays, and a status
    nobody read is unknown, as in a run."""
    if all(i.endswith(STATUS) for i in rows):
        return {i: {**r, "refused": why} for i, r in rows.items()}
    keep = ("batch", "usage", "started", "ended", "s", "trace_id")
    return {
        i: r if r["by"] == "model" else {"by": exam_set.REFUSED, "refused": why} | {k: r[k] for k in keep if k in r}
        for i, r in rows.items()
    }


def _calls(usage: Mapping) -> int:
    return len(usage.get("requests") or [None])


def answered_by(rows: Iterable[Mapping]) -> dict[str, int]:
    """How many answers each model gave, as the service named it; the plain rule's under the stand-in's name."""
    return dict(Counter(_answered(r) for r in rows))


def _answered(row: Mapping) -> str:
    usage = row.get("usage") or {}
    by = row.get("by") or _by(usage)
    if by != "model":
        return model.STAND_IN if by == "code" else by
    return str(usage.get("answered_by") or usage.get("model") or "not said")


class Sheet:
    """The answers so far, on disk after every case."""

    def __init__(self, path: Path, header: dict) -> None:
        self.path, self.part = path, path.with_suffix(".partial.json")
        self.lock = threading.Lock()
        doc = json.loads(self.part.read_text()) if self.part.exists() else {}
        self.header, self.answers = header, dict(doc.get("answers") or {})
        self.open: dict[str, dict] = dict(doc.get("open") or {})  # what was tried of a question without an answer
        if doc:
            old = doc["run"]
            differs = [
                k
                for k in ("model", "model_via", "model_per_job", "prompt", "scorer", "trial")
                if old.get(k) != header.get(k)
            ]
            if differs:
                raise Stopped(
                    f"{self.part.name} was begun with another {', '.join(differs)}: finish it that way, or delete it"
                )
            self.header = {**old, "resumed": [*old.get("resumed", []), header["started"]]}

    def _write(self, path: Path) -> None:
        doc = {"run": self.header, "answers": self.answers} | ({"open": self.open} if self.open else {})
        safety.write_whole(path, json.dumps(doc, indent=1))

    def tried(self, job: Job, usage: dict) -> None:
        with self.lock:
            self.open[_key(job)] = usage
            self._write(self.part)

    def add(self, job: Job, rows: dict[str, dict]) -> int:
        with self.lock:
            self.open.pop(_key(job), None)
            self.answers |= rows
            self._write(self.part)
            return len(self.answers)

    def finish(self) -> dict:
        if self.path.exists():
            raise Stopped(f"{self.path.name} exists and is not replaced; the new answers are in {self.part.name}")
        self.header |= {"ended": utc_now(), "answered_by": answered_by(self.answers.values())}
        self._write(self.path)
        self.part.unlink(missing_ok=True)
        return {"run": self.header, "answers": self.answers}


def header(trial: dict | None) -> dict:
    """What the answers are made with. A trial also keeps the words it tried, so a dropped wording is not lost."""
    out = {**machine.stamp(time.time()), "method": exam_set.METHOD, "scorer": exam_score.SCORER}
    out |= machine.model_in_use()
    if trial is not None:
        words = {name: f"{j.rules}\n{j.shape}" for name, j in prompts.JOBS.items()}
        out["trial"] = {**trial, "words": {"system": prompts.SYSTEM, **words}}
    return out


def ready() -> None:
    """Ask the model once before any case. A missing route, key or quota stops the exam here."""
    model.STRICT = True
    try:
        model.check_settings()
        harness.model_reachable()
    except (settings.SettingError, model.ModelUnavailable, RuntimeError) as e:
        raise Stopped(str(e)) from e


# What a memory search answers in a trial. The hit is about another line, with numbers no case has: one that
# turns up on a card came from the tool, not from the line's data.
MEMORY = {
    "hit": [{"line": 7, "description": "Stem spacer 7.77 mm", "qty": 7777, "dist": "dk", "unit_price": 77.77}],
    "empty": [],
    "down": {"error": "the memory cannot be read now"},
}


def fake_memory(kind: str) -> list[str]:
    """Give the agents a search that always answers the same. Returns the list its searches are noted in."""
    from lookagain import crew

    asked: list[str] = []

    class Search(crew.SearchMemory):
        def _run(self, words: str = "", **_ignored: object) -> str:
            asked.append(words)
            return json.dumps(MEMORY[kind])

    crew.tools = lambda: [Search()]
    return asked


class Asker:
    """Asks jobs side by side until all are answered or the exam must stop."""

    def __init__(self, name: str, max_calls: int | None, sheet: Sheet | None = None) -> None:
        self.name, self.max_calls, self.sheet = name, max_calls, sheet
        self.calls, self.why = 0, ""
        self.refused: list[Job] = []
        self.stop, self.lock = threading.Event(), threading.Lock()

    def _halt(self, why: str) -> None:
        with self.lock:
            self.why = self.why or why
        self.stop.set()

    def _tried(self, job: Job, usage: dict) -> dict:
        """Keep what was tried of a question that has no answer yet, so it goes on from there."""
        if usage.get("requests") and self.sheet:
            self.sheet.tried(job, usage)
        return usage

    def one(self, job: Job, last: bool = False) -> dict[str, dict] | None:
        """The answers of one question, or None when it has none yet: the exam stopped, or the service turned
        it down for the first time. `last`: turned down again, it is saved as refused."""
        usage: dict = self.sheet.open.get(_key(job), {}) if self.sheet else {}
        before = _calls(usage) if usage else 0
        for wait in (*WAITS, None):
            if self.stop.is_set():
                return None
            if self.max_calls is not None and self.calls >= self.max_calls:
                self._halt(f"--max-calls {self.max_calls} is used up")
                return None
            try:
                rows, usage = ask(self.name, job, usage)
            except model.ModelUnavailable as e:
                self._tried(job, e.usage)
                self._halt(str(e))
                return None
            with self.lock:
                self.calls += _calls(usage) - before
            before = _calls(usage) if usage.get("requests") else 0
            if why := turned_down(usage):
                if last:
                    return _without_answer(rows, why)
                # an answer that was withheld is none, also when some of its text came: the question has that look again
                kept = [r for r in usage.get("rejected", []) if r["why"] != "empty" and not r.get("withheld")]
                usage = {**usage, "rejected": kept}
                self._tried(job, usage)
                self.refused.append(job)
                return None
            if not usage.get("error"):  # an answer the check refused is an answer; no answer at all is not
                return rows
            self._tried(job, usage)
            log("exam_call_failed", "warning", case=job[1][0]["id"], code=usage["error"], wait_s=wait)
            if wait is not None:
                self.stop.wait(wait)
        self._halt(f"{job[1][0]['id']}: the service gave no answer {len(WAITS) + 1} times ({usage['error']})")
        return None

    def _pass(self, todo: list[Job], keep: Callable[[Job, dict[str, dict]], None], last: bool) -> None:
        def work(job: Job) -> None:
            if (rows := self.one(job, last)) is not None:
                keep(job, rows)

        with ThreadPoolExecutor(max_workers=config.MODEL_PARALLEL) as pool:
            list(pool.map(work, todo))
        if self.stop.is_set():
            raise Stopped(self.why)

    def all(self, todo: list[Job], keep: Callable[[Job, dict[str, dict]], None]) -> None:
        """Every question, then once more those the service turned down."""
        answered = bool(self.sheet and self.sheet.answers)  # before a cut: the service does take cases of this set
        self._pass(todo, keep, last=False)
        if len(todo) > 1 and len(self.refused) == len(todo) and not answered:  # then it is not the cases
            raise Stopped("the service refused every case: check LA_MODEL and LA_MODEL_VIA; no case is used up")
        again, self.refused = self.refused, []
        self._pass(again, keep, last=True)


def _told(job: Job, answers: Mapping[str, dict]) -> Job:
    """A card's question with what its status was read as."""
    kind, cs = job
    if kind != "card" or not (got := answers.get(cs[0]["id"] + STATUS)):
        return job
    return kind, [{**cs[0], "life": got["life"]}]


def run_set(d: Path, path: Path, todo: list[Job], trial: dict | None, max_calls: int | None) -> dict:
    """Ask every question once and return the finished answers file."""
    sheet = Sheet(path, header(trial))
    left = [j for j in todo if any(c["id"] not in sheet.answers for c in j[1])]
    total = sum(len(cs) for _, cs in todo)
    print(f"{total - sum(len(cs) for _, cs in left)} of {total} cases answered before", file=sys.stderr, flush=True)

    def keep(job: Job, rows: dict[str, dict]) -> None:
        print(f"{sheet.add(job, rows)} of {total} answered ({job[1][0]['id']})", file=sys.stderr, flush=True)

    asker = Asker(d.name, max_calls, sheet)
    asker.all([j for j in left if j[0] == "status"], keep)
    asker.all([_told(j, sheet.answers) for j in left if j[0] != "status"], keep)
    return sheet.finish()


def repeat(d: Path, path: Path, todo: list[Job], trial: dict | None, times: int, max_calls: int | None) -> dict:
    """Ask the same questions `times` times and count how often each case is right: n of n is a fix, less is luck."""
    head, seen = {**header(trial), "times": times}, {}
    lock = threading.Lock()

    def keep(job: Job, rows: dict[str, dict]) -> None:
        with lock:
            for i, r in rows.items():
                seen.setdefault(i, []).append(r)
            print(f"{sum(map(len, seen.values()))} answers ({job[1][0]['id']})", file=sys.stderr, flush=True)

    asker = Asker(d.name, max_calls)
    asker.all([j for _ in range(times) for j in todo if j[0] == "status"], keep)
    read = [{i: rows[n] for i, rows in seen.items() if len(rows) > n} for n in range(times)]
    asker.all([_told(j, read[n]) for n in range(times) for j in todo if j[0] != "status"], keep)
    out = {}
    for i, rows in seen.items():
        if i.endswith(STATUS):
            out[i] = {"right": None, "of": len(rows), "why": [], "answers": rows}  # judged with the line's card
            continue
        why = [
            [r["refused"]]
            if r["by"] == exam_set.REFUSED
            else [v.why for v in exam_score.verdicts(d, {i: r}, exam_score.SCORER) if v.why]
            for r in rows
        ]
        out[i] = {"right": sum(not w for w in why), "of": len(rows), "why": [w for w in why if w], "answers": rows}
    who = answered_by(r for rows in seen.values() for r in rows)
    doc = {"run": {**head, "ended": utc_now(), "answered_by": who}, "cases": out}
    if path.exists():
        path = path.with_suffix(f".{os.getpid()}.json")
        safety.write_whole(path, json.dumps(doc, indent=1))
        raise Stopped(f"that file exists and is not replaced; the new answers are in {path.name}")
    safety.write_whole(path, json.dumps(doc, indent=1))
    return doc
