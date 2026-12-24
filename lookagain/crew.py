"""The model work as a CrewAI crew of five agents: the line matcher (matches parts-list lines to
offers, one reason each), the acknowledgement reader (reads the USD price a supplier's note
confirms), the status reader (says what a supplier's status text means for a part), the question reader (says what an
acknowledgement still asks of us) and the card writer (words the
purchasing manager's card for a line that changed).

Durability has one owner, Dapr. Each agent's task runs as a one-task crew inside the Dapr
activity that needs it (match_batch, reconcile, write_card, ack_card), the pattern in Dapr's CrewAI guide
(https://docs.dapr.io/developing-ai/agent-integrations/crewai/). A finished task is replayed from
the workflow history and never asked again; a task cut off by a kill is asked again as a whole.
CrewAI's own memory, planning, checkpoints, telemetry and tracing are all off.

The crew's only tool is a read-only search of this run's memory in Relate, through Relate's
read-only MCP server, given to the acknowledgement reader and the card writer. No agent has a tool
that writes, orders or approves. The status reader and the question reader have none: their text is all they need. Nor has the line matcher: every offer it weighs is in its task,
and with the tool's instructions added, a batch of ten lines made a prompt the model endpoint
answered with nothing (found by blind-7: every match batch fell back).

The agents answer through the same model as before (model.py: Gemini, Claude, or the stand-in);
every answer is still checked by code there, and the tokens are counted per agent.
"""

from __future__ import annotations

import json
from collections.abc import Callable

from . import config, prompts, settings, trace
from .log import error_code, log
from .safety import run_of

settings.force(
    {
        "CREWAI_DISABLE_TELEMETRY": "true",
        "OTEL_SDK_DISABLED": "true",
        "CREWAI_DISABLE_TRACKING": "true",
        "CREWAI_TRACING_ENABLED": "false",
        "CREWAI_DISABLE_VERSION_CHECK": "true",
    }
)  # before crewai is imported, whatever the shell says: no calls home

from crewai import Agent, Crew, Process, Task  # noqa: E402
from crewai.crews.crew_output import CrewOutput  # noqa: E402
from crewai.llms.base_llm import BaseLLM  # noqa: E402
from crewai.tools import BaseTool  # noqa: E402

ON = settings.text("LA_CREW") != "0"


NO_TOOLS = {"match", "read_status", "read_open"}
SEARCH_TOP = 5  # hits one search returns

AGENTS = prompts.AGENTS  # the texts live in prompts.py

Send = Callable[[str], tuple[str, int | None, int | None]]  # one model call: text, tokens in, tokens out


class ModelLLM(BaseLLM):
    """CrewAI's model slot, filled by look-again's own model call; counts this agent's tokens."""

    send: Send
    used: list[tuple[int, int]] = []

    def call(self, messages: str | list, *args: object, **kwargs: object) -> str:
        prompt = messages if isinstance(messages, str) else "\n\n".join(str(m.get("content", "")) for m in messages)
        text, tin, tout = self.send(prompt)
        self.used.append((tin or 0, tout or 0))
        # tell CrewAI too, so its own usage record (CrewOutput.token_usage) counts this call
        try:
            self._track_token_usage_internal(
                {"prompt_tokens": tin or 0, "completion_tokens": tout or 0, "total_tokens": (tin or 0) + (tout or 0)}
            )
        except (AttributeError, KeyError, TypeError) as e:  # CrewAI's count only; the trace keeps ours
            log("crewai_usage_not_counted", "warning", code=error_code(e))
        return text

    def supports_function_calling(self) -> bool:
        return False


class SearchMemory(BaseTool):
    name: str = "search_memory"
    description: str = prompts.SEARCH_TOOL
    po: str = ""  # bound by code when the tool is made: the model cannot point it at another PO

    def _run(self, words: str = "", **_ignored: object) -> str:
        """Matching lines as JSON. When the memory cannot be read the agent is told so, and answers
        from what its task gives it."""
        from .memory import Memory

        if not self.po:
            return json.dumps({"error": "no PO for this task"})
        try:
            return json.dumps(Memory().search(self.po, words, SEARCH_TOP))
        except Exception as e:  # noqa: BLE001  the tool is a help, not a need: the task goes on
            log("memory_search_failed", "warning", code=error_code(e))
            return json.dumps({"error": "the memory cannot be read now"})


def tools() -> list[BaseTool]:
    return [SearchMemory(po=trace.current_po() or "")]


def _keep(out: CrewOutput) -> None:
    """CrewAI's own record of the task (CrewOutput): its task and agent, its output format, and its
    usage metrics, one line per task in runs/<run>/crewai.jsonl. The answer text stays in the trace."""
    inst = trace.current_instance()
    run = run_of(inst) if inst else None
    if not run:
        return
    try:
        t = out.tasks_output[0]
        row = {
            "instance": inst,
            "task": t.name,
            "agent": t.agent,
            "output_format": str(t.output_format.value),
            "answer_chars": len(t.raw or ""),
            "tool_failures": t.tool_failures,
            "token_usage": out.token_usage.model_dump(),
        }
        with (config.RUNS / run / "crewai.jsonl").open("a") as w:
            w.write(json.dumps(row) + "\n")
    except Exception as e:  # noqa: BLE001  a record only: never fail the task (its answer is already paid for)
        log("crewai_record_not_kept", "warning", run=run, instance=inst, code=error_code(e))


def ask(task: str, prompt: str, send: Send, with_tools: bool = True) -> tuple[str, int, int, dict]:
    """One task for one agent, as a one-task crew. Returns the answer text, tokens in and out,
    and who answered (the agent's role and how many model calls it made). with_tools=False: the
    same agent without its tool (see model.complete)."""
    llm = ModelLLM(model=(settings.find("LA_MODEL") or "stand-in"), send=send, used=[])
    agent = Agent(
        **AGENTS[task],
        llm=llm,
        tools=[] if task in NO_TOOLS or not with_tools else tools(),
        allow_delegation=False,
        max_iter=3,
        max_retry_limit=0,  # model.py alone decides whether a failed call is made again
        verbose=False,
    )
    t = Task(
        name=task,
        description=prompt,
        agent=agent,
        expected_output=prompts.EXPECTED_OUTPUT,
    )
    out = Crew(
        agents=[agent],
        tasks=[t],
        process=Process.sequential,
        memory=False,
        planning=False,
        tracing=False,
        verbose=False,
    ).kickoff()
    tin, tout = sum(u[0] for u in llm.used), sum(u[1] for u in llm.used)
    if not isinstance(out, CrewOutput):
        raise TypeError("the crew streamed its answer, which was not asked for")
    _keep(out)
    return (
        out.raw,
        tin,
        tout,
        {
            "agent": AGENTS[task]["role"],
            "agent_calls": len(llm.used),
            **({} if with_tools or task in NO_TOOLS else {"without_tool": True}),
        },
    )
