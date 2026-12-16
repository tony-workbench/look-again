"""The model work as a CrewAI crew of three agents: the line matcher (matches parts-list lines to
offers, one reason each), the acknowledgement reader (reads the USD price a supplier's note
confirms) and the card writer (words the purchasing manager's card for a line that changed).

Durability has one owner, Dapr. Each agent's task runs as a one-task crew inside the Dapr
activity that needs it (match_batch, reconcile, write_card, ack_card), the pattern in Dapr's CrewAI guide
(https://docs.dapr.io/developing-ai/agent-integrations/crewai/). A finished task is replayed from
the workflow history and never asked again; a task cut off by a kill is asked again as a whole.
CrewAI's own memory, planning, checkpoints, telemetry and tracing are all off.

The crew's only tool is a read-only search of this run's memory in Relate, through Relate's
read-only MCP server, given to the acknowledgement reader and the card writer. No agent has a tool
that writes, orders or approves. The line matcher has none: every offer it weighs is in its task,
and with the tool's instructions added, a batch of ten lines made a prompt the model endpoint
answered with nothing (found by blind-7: every match batch fell back).

The agents answer through the same model as before (model.py: Gemini, Claude, or the stand-in);
every answer is still checked by code there, and the tokens are counted per agent.
"""
from __future__ import annotations

import json
import os
import sys

for _k, _v in {"CREWAI_DISABLE_TELEMETRY": "true", "OTEL_SDK_DISABLED": "true", "CREWAI_DISABLE_TRACKING": "true",
               "CREWAI_TRACING_ENABLED": "false", "CREWAI_DISABLE_VERSION_CHECK": "true"}.items():
    os.environ[_k] = _v   # before crewai is imported, whatever the shell says: no calls home

from crewai import Agent, Crew, Process, Task  # noqa: E402
from crewai.llms.base_llm import BaseLLM  # noqa: E402
from crewai.tools import BaseTool  # noqa: E402

ON = os.environ.get("LA_CREW", "1") != "0"


NO_TOOLS = {"match"}

AGENTS = {
    "match": {"role": "Line matcher",
                    "goal": "Match every parts-list line to the supplier offer it should be ordered from, with one short reason each",
                    "backstory": "You buy parts for an electric-bike assembly line and know what each part is for."},
    "read_ack": {"role": "Acknowledgement reader",
                 "goal": "Read the USD unit price a supplier's acknowledgement note confirms, using only numbers in the note",
                 "backstory": "You check supplier acknowledgements against what was ordered."},
    "ask_card": {"role": "Card writer",
                 "goal": "Word the purchasing manager's card for a line that changed, using only the facts and options given",
                 "backstory": "You write short, exact notes a busy manager can decide on in seconds."},
}


class ModelLLM(BaseLLM):
    """CrewAI's model slot, filled by look-again's own model call; counts this agent's tokens."""
    send: object = None
    used: list = []

    def call(self, messages, tools=None, callbacks=None, available_functions=None,
             from_task=None, from_agent=None, response_model=None):
        prompt = messages if isinstance(messages, str) else "\n\n".join(str(m.get("content", "")) for m in messages)
        text, tin, tout = self.send(prompt)
        self.used.append((tin or 0, tout or 0))
        # tell CrewAI too, so its own usage record (CrewOutput.token_usage) counts this call
        try:
            self._track_token_usage_internal({"prompt_tokens": tin or 0, "completion_tokens": tout or 0,
                                              "total_tokens": (tin or 0) + (tout or 0)})
        except Exception:   # noqa: BLE001  CrewAI's count only; the trace keeps ours
            pass
        return text

    def supports_function_calling(self) -> bool:
        return False


class SearchMemory(BaseTool):
    name: str = "search_memory"
    description: str = ("Read-only search of this run's parts list in Relate (words and vectors), through Relate's "
                        "read-only MCP server. Input: words. Returns matching lines as JSON.")
    po: str = ""   # bound by code when the tool is made: the model cannot point it at another PO

    def _run(self, words: str = "", **_ignored) -> str:
        from .memory import Memory
        if not self.po:
            return json.dumps({"error": "no PO for this task"})
        return json.dumps(Memory().search(self.po, words, 5))


def tools() -> list:
    from . import trace
    return [SearchMemory(po=trace.current_po() or "")]


def _keep(task: str, out) -> None:
    """CrewAI's own record of the task (CrewOutput): its task and agent, its output format, and its
    usage metrics, one line per task in runs/<run>/crewai.jsonl. The answer text stays in the trace."""
    from . import config, trace
    inst = trace.current_instance()
    if not inst:
        return
    from .safety import run_of
    run = run_of(inst)
    if not run:
        return
    try:
        t = out.tasks_output[0]
        row = {"instance": inst, "task": t.name, "agent": t.agent, "output_format": str(t.output_format.value),
               "answer_chars": len(t.raw or ""), "tool_failures": t.tool_failures,
               "token_usage": out.token_usage.model_dump()}
        with (config.RUNS / run / "crewai.jsonl").open("a") as w:
            w.write(json.dumps(row) + "\n")
    except Exception as e:   # noqa: BLE001  a record only: never fail the task (its answer is already paid for)
        print(f"crewai record not kept: {type(e).__name__}", file=sys.stderr)


def ask(task: str, prompt: str, send, with_tools: bool = True) -> tuple[str, int, int, dict]:
    """One task for one agent, as a one-task crew. Returns the answer text, tokens in and out,
    and who answered (the agent's role and how many model calls it made). with_tools=False: the
    same agent without its tool (see model.complete)."""
    llm = ModelLLM(model=os.environ.get("LA_MODEL", "stand-in"), send=send, used=[])
    agent = Agent(**AGENTS[task], llm=llm, tools=[] if task in NO_TOOLS or not with_tools else tools(), allow_delegation=False,
                  max_iter=3, verbose=False)
    t = Task(name=task, description=prompt, agent=agent,
             expected_output="JSON only, in exactly the shape given, nothing before or after it")
    out = Crew(agents=[agent], tasks=[t], process=Process.sequential, memory=False, planning=False,
               tracing=False, verbose=False).kickoff()
    tin, tout = sum(u[0] for u in llm.used), sum(u[1] for u in llm.used)
    _keep(task, out)
    return out.raw, tin, tout, {"agent": AGENTS[task]["role"], "agent_calls": len(llm.used),
                                **({} if with_tools or task in NO_TOOLS else {"without_tool": True})}
