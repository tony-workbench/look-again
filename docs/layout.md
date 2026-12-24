# Which file does what

`lookagain/` is the agent. Every file starts with a sentence that says what it is for.

| Part | Files in `lookagain/` |
|---|---|
| Workflow | `workflow.py` registers it; `workflow_run.py` the purchase, `workflow_lines.py` a line that waits for a person, `workflow_build.py` deliveries and late parts, `workflow_base.py` shared |
| Activities | `activities.py` lists them; `activities_approve.py`, `_order.py`, `_cards.py`, `_delivery.py`, `_acks.py`, `_base.py` |
| Supplier | `supplier.py` every call to it; `distributor.py` the simulated supplier; `decide.py` the re-check of ways 2 and 3 |
| Rules and brakes | `rules.py` Rulegate; `safety.py` Stop and breakers; `budget.py` tokens per day; `run_clock.py` time left |
| Model | `model.py` the six jobs; `prompts.py` every text; `model_routes.py` the services, `claude_program.py` the one through the `claude` program; `model_checks.py` and `text_numbers.py` the checks; `lifecycle.py` what a supplier's status means, `activities_status.py` reads each one once, `dates.py` and `months.json` the last order date; `open_answers.py` whether an acknowledgement still waits for our answer; `crew.py` the agents; `fal_openai.py` the converter for Nasiko |
| Memory | `graph.py` and `cypher.py` Relate; `memory.py` its read-only MCP server |
| Records | `trace.py`, `trace_stats.py`, `records.py`, `redact.py`, `log.py`, `nasiko.py`, `nasiko_setup.py`, `outbox.py` |
| Checks on a run | `replay.py` and `replay_checks.py`; `score.py`; `attacks.py`; `stops.py`; `whatif.py` |
| Test runs | `harness.py` and `harness_*.py`; `machine.py`; `version.py`; `run_name.py` which names a run may have; `target.py` local or Catalyst; `forget.py` |
| Console | `web.py`; `web_guard.py` who may ask; `web_inbox.py`, `web_live.py`, `web_runs.py`, `web_state.py`; `schemas.py` |
| Data | `bom.py` and `bom_*.py` the parts list; `config.py`; `settings.py` every environment variable |

| Folder | What is in it |
|---|---|
| `web/static/` | The console and the phone inbox |
| `demo/` | The browser app (`index.html`, `try.js`, `try/`), the recorded pages and their data |
| `scripts/` | Commands: checks (`verify*`, `fresh_clone_check.sh`, `crash_run.sh`), services (`stack*`, `nasiko.sh`, `catalyst*`, `doctor.py`, `pins.py`, `setup.sh`), fault runs and exams (`break_it.py`, `local_faults.py`, `response_times.py`, `recovery_exam.py`, `judge_exam.py`, `exam*.py`), records (`export_records.py`, `pack_records.py`, `records_manifest.py`, `step_times.py`, `code_id.py`), publishing (`publish.py`), demo and video |
| `policy/` | The purchasing rules, for people (`.md`) and for Rulegate (`.json`) |
| `tests/` | [What each file covers](../tests/README.md); `cases.toml` lists the cases of `verify.sh`; `browser/` the page tests |
| `exams/` | Test sets for the model, with labels, answers and scores |
| `runs/` | The recorded runs. Everything else in it stays on the machine |
| `records/` | Every break and recovery run, packed; `tests/records-manifest.json` has each archive's SHA-256, runs and dates, and `python scripts/records_manifest.py` compares them |
| `components/` | Dapr's pub/sub and state for a local run |
| `video/` | The film, its short silent copies, its text and voice, and [what was checked](../video/notes.md) |
| `hooks/` | Git hooks |
| `investigations/` | What went wrong with the project's own checks |
