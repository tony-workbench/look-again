"""docs/prompts.md and docs/agent-capabilities.md say what the code sends and allows."""

import re
from pathlib import Path

from lookagain import activities_approve, activities_cards, config, crew, model, model_routes, prompts

ROOT = Path(__file__).resolve().parents[1]
WORDS = (ROOT / "docs/prompts.md").read_text()
CAN = (ROOT / "docs/agent-capabilities.md").read_text()


def test_version_and_hashes():
    assert f"Version **{prompts.PROMPT_VERSION}**" in WORDS
    hashes = prompts.prompt_hashes()
    for job, about in prompts.JOBS.items():
        row = next(
            r for r in WORDS.splitlines() if r.startswith(f"| `{job}` | {prompts.AGENTS[about.agent]['role']} |")
        )
        assert f"`{hashes[job]}`" in row
    for shared in ("system", "agents", "again"):
        assert f"`{shared}` `{hashes[shared]}`" in WORDS
    assert f"`{hashes['all']}`" in WORDS


NEWEST = WORDS[WORDS.index("## Version 3 to version 4") :]
OLD, NEW = WORDS[: WORDS.index("## Version 2 to version 3")], WORDS[WORDS.index("## Version 2 to version 3") :]


def change(page, job):
    row = next(r for r in page.splitlines() if r.startswith(f"| `{job}` | ") and " to " in r)
    was, now, net = map(int, re.search(r"(\d+) to (\d+), ([+-]\d+)", row).groups())
    assert net == now - was
    return row, now


def test_the_length_of_each_change():
    """The last change of a job ends at the length its words have now."""
    changed = ("read_ack", "read_status")
    for job in changed:
        assert change(NEW, job)[1] == len(prompts.JOBS[job].rules)
    assert change(NEWEST, "read_open")[1] == len(prompts.JOBS["read_open"].rules)
    for job in prompts.JOBS.keys() - {*changed, "read_open"}:
        assert change(OLD, job)[1] == len(prompts.JOBS[job].rules)
    was = sum(change(OLD, job)[1] for job in ("match", "read_ack", "ask_card", "replan"))
    assert was == 2919 and "Together +189 characters" in OLD


def test_the_new_words_are_the_ones_in_use():
    for job in ("match", "ask_card", "replan"):
        row = change(OLD, job)[0]
        for quote in re.findall(r'"([^"]+)"', row.split("|")[3]):
            assert quote in prompts.JOBS[job].rules


def test_agents_and_tools():
    for job, agent in prompts.AGENTS.items():
        row = next(r for r in CAN.splitlines() if r.startswith(f"| {agent['role']} |"))
        assert ("nothing" in row) == (job in crew.NO_TOOLS)
        assert ("`search_memory`" in row) == (job not in crew.NO_TOOLS)
    assert f"at most {crew.SEARCH_TOP} a time" in CAN
    assert f"the last {activities_cards.LAST_READS} readings" in CAN


def test_limits():
    limits = {
        "MATCH_BATCH": activities_approve.MATCH_BATCH,
        "MODEL_PARALLEL": config.MODEL_PARALLEL,
        "MAX_ANSWER_TOKENS": model_routes.MAX_ANSWER_TOKENS,
        "MAX_NOTE_CHARS": model.MAX_NOTE_CHARS,
    }
    told = {name: int(value) for value, name in re.findall(r"^\| [^|]+ \| (\d+)[^|]* \| `(\w+)` \|", CAN, re.M)}
    example = dict(re.findall(r"^#? ?(LA_\w+)=(\S+)", (ROOT / ".env.example").read_text(), re.M))
    assert told == {name: limits.get(name) or int(example[name]) for name in told}
    assert set(limits) < set(told)
    assert f"USD {config.DIRECTOR_LIMIT:,.0f}" in CAN and f"USD {config.LINE_DIRECTOR_LIMIT:,.0f}" in CAN
