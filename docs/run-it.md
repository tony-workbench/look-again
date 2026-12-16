# Run it

The recorded runs need nothing but Python; a new run needs the services below. The short version is in the [README](../README.md).

## Verify the recording offline


From a checkout with Python 3.11–3.13, install the dependencies once. Replay uses saved files and needs no accounts or running services.

```bash
python -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
python -m lookagain.replay s0-look_again --nasiko-saved --supplier-saved
```

Expect 3,363 trace records, 326 matching decisions and 162 supplier orders with zero discrepancies. Try the control below. It **should exit with code 1** and identify both display orders.

```bash
python -m lookagain.replay s0-plain --supplier-saved
```

The supplier check compares saved receipts with the buyer's sends and lookups. It groups orders by purchase order, line and supplier. It cannot detect changes made consistently to every saved copy. [See the replay code](../lookagain/replay.py) and [the integration map](#what-it-is-built-on).

**Simulation scope.** The supplier, stock, prices, manager responses and disruptions are simulated. The recorded comparison ran on Diagrid Catalyst with Gemini (`gemini-4-hydrogen`). [Run data](../runs/scoreboard.json) · [Prior work](#prior-work-and-what-is-new)

## See the demo


The [recorded walkthrough](https://tony-workbench.github.io/look-again/demo/walkthrough.html) walks through the whole run in 19 short animated scenes: reading the offers, matching the lines, the two signatures and the deputy, the checked orders, the price rise, the automatic brakes, the crash and the lookup that keeps the display order from going out twice, the battery split, the supplier confirmations, the rushed parts and the 500 bikes clear to build. Serve it with `python -m http.server -d demo` and open [localhost:8000](http://localhost:8000).

## Run it live


The **step-by-step** page has two screens: **The run** and **The workflow**. The public copy loads the recorded run without credentials. To drive a new run, start the stack below and open [the local live view](http://127.0.0.1:8700/demo/live.html?live).

**The run:** the whole purchase in eleven steps, on the EB-1 bike:

1. the supplier offers read for all 161 lines,
2. the lines matched to their offers, in nine batches (twelve lines have more than one supplier),
3. the whole order signed by the manager and the director (a reminder after 2 hours, a deputy after 4 if nobody answers),
4. the parts being ordered, each order checked by Rulegate first,
5. the computer going down right after the display order (line 123) went out,
6. the same run coming back,
7. the lookup Rulegate asks for before a resend, which finds that order instead of sending it again,
8. the one question Rulegate sends back to the manager (the batteries, line 131),
9. every line ordered, next to three other ways of recovering,
10. the two parts that would arrive after production starts (one card each, each expedite paid once),
11. and the build cleared to start.

The bike in the picture is put together piece by piece as its parts are ordered; a part in doubt waits in a card, with a dotted line to the empty place where it goes. The numbers come from recorded runs in `runs/`.

Each step of the run also names the apps it used, with one record each holds for it, read back from the app itself: Relate's 335 offers when the offers are read, the CrewAI line matcher's 9 tasks, Diagrid Catalyst's 2 workers on one workflow at the crash, Nasiko's one trace across it, and Rulegate's 323 checks once every line is ordered.

**The workflow:** the workflow map, fourteen steps in three lanes (before the crash, after the restart, the deliveries) with the crash as a red break between them. Each step is a picture, one count from the run's own records, and small marks for the Durable Workflow pieces it uses (activity, retry policy, durable timer, external event, child workflow, continue-as-new, replay, workflow output), named once in the legend.

- A blue picture is a check sent to a person (the PO approval, the line-131 card and the late-part cards, all to the manager's phone); the red bar between the lanes is the crash.
- Coloured dots say which service did the step (Diagrid Catalyst, Relate, Rulegate, CrewAI, Nasiko); the step of the run last shown is lit, and a click on a box opens that step.
- Under the map, one tile per number of the replay check made from the trace alone (Rulegate's decisions made again with none different, the hash chain unbroken, no order without approval, nothing sent twice, one instance across both workers).

**Approvals inside the run:** each step also shows the approval part it belongs to: who answers when nobody does (two signatures), the automatic brakes and the higher confirmed price (ordering), the order nobody can confirm (the crash), what one approval allows (line 131), and every question of the run in order (late parts).

- **Automatic Stop.** In [`break-09`](../runs/break-09/result.json), repeated supplier errors triggered Stop. The replacement worker stayed stopped until a person pressed Resume.
- **Higher confirmed price.** In [`break-12`](../runs/break-12/result.json), the supplier confirmed USD 0.1944 per piece against an approved USD 0.18. The purchasing manager chose to ask the supplier to bill the approved price.


**To choose the break live,** start the full stack (below), run `python -m lookagain.web`, open `http://127.0.0.1:8700/demo/live.html?live`, press **Start the run**, then **Pull the plug**. The worker is killed right after its next order goes out. To reproduce the recorded breakpoint, open **Options** and tick **Break after sending line 123** before starting. The page shows the offers being read, the two signatures, the orders, the worker going down and coming back, the supplier being asked first, the question to the manager, and the deliveries until the build can start: four to five minutes in all. **Stop every order** holds the run where it is until you press **Resume**. Without a break the run orders straight through.

To run on Diagrid Catalyst instead of the local Dapr stack, start the stack with `LA_TARGET=catalyst scripts/stack.sh` and launch the console with `scripts/catalyst.sh python -m lookagain.web`. The local Dapr stack runs the same interruption.

## What it is built on


Every step of a run is done on, or recorded by, one of these services; the step-by-step table, with the Durable Workflow piece behind each step, is in [docs/how-it-works.md §0](how-it-works.md#0-every-step-the-durable-workflow-piece-it-is-and-the-service-behind-it).

| Service | What it does here | What breaks without it |
|---|---|---|
| **Diagrid Catalyst** (Dapr Workflow, pub/sub, key-value store) | Runs the buyer as one durable workflow; after the kill a new worker finishes the same instance from history. The supplier's acknowledgements arrive over its pub/sub, and the Stop switch is a key in its key-value store that every worker reads. (see the note below the table) | The run starts over: 123 duplicate orders (way 1) |
| **Rulegate** | Decides every order against the purchasing rules: allow, do first (look it up, or ask the manager), or block, with the rule and the line of `policy/purchasing.md` behind each answer. Its history of the run (approvals, changes, lookups, orders) is a Relate store of its own, which the new worker reopens after the crash | The approval check is code nobody can read as rules: why line 131 went back to the manager, and why line 123 was looked up and not resent, is not written anywhere a person checks |
| **Relate** | Holds the "order begun" records, approvals, offer history and the manager's answers; a read-only MCP server answers "why was line 131 handled this way?" in one graph walk | The worker cannot tell whether line 123 went out, so it either resends (way 2) or re-asks everything (way 3) |
| **Nasiko** | One trace per workflow instance: the killed worker in red, the steps kept from history, the one lookup, each crew agent's calls. Every model call goes through its LLM router (tokens and cost on the router's own span) and every memory read through its MCP gateway. Its copy of the trace is the witness the replay check compares the trace file with | Nobody can see where the run stopped or prove nothing was redone, and the model's cost is not counted anywhere |
| **CrewAI** | The three model tasks as agents: the line matcher, the acknowledgement reader and the card writer, each run as a one-task crew inside the Dapr activity that needs it, so Catalyst keeps each finished task and a kill redoes only the one it cut off. The reader and the writer have one read-only tool, a search of the run's memory in Relate | The model work is one opaque prompt per step; no agent can look anything up, and nothing hands a changed price from the reader to the writer |

**Diagrid Catalyst quota.** In the final runs the free plan's monthly request quota had run out for pub/sub and the key-value store:

- the buyer asked the supplier instead;
- the file switch held Stop;
- every refused write was kept in Dapr's formats on the machine that ran it (`runs/catalyst-outbox/`, not in this repo);
- each finished execution was exported in Diagrid's archive format before it was purged (`runs/catalyst-archive/`, also only on that machine).

`scripts/catalyst_archive.py upload` writes them to Catalyst once the plan allows.

All 360 saved history archives were copied into the `look-again` project's Catalyst key-value store and read back against their original files. `scripts/catalyst_archive.py check <instance>` reads back an individual archive.

A [live rehearsal](https://catalyst.diagrid.io/workflows/look-again/live-150506-150511?project=look-again) used the deterministic model stand-in and the hosted Catalyst workflow engine. A worker was killed after sending line 123. Its replacement resumed the same instance, found the original supplier order, and completed the run with zero duplicate orders and all 500 bikes cleared to build.

`python -m lookagain.nasiko <run>` reads the trace back from Nasiko's API and prints the link to open it in Nasiko's web UI.

Nasiko labels a session "failed" when any span is an error; a Look Again run always has error spans (the killed worker, rate-limit retries), so the label shows the crash, not a failed order.

Details per service, the retry rules for every external action, evidence files and decisions: [docs/how-it-works.md](how-it-works.md). The background (the plant, its purchasing flow, why it is built this way, sources): [docs/background.md](background.md).

## Run everything


Requirements: Python 3.11 to 3.13 (CrewAI does not install on 3.14 yet), Redis, the Dapr binaries (`dapr init --slim`), the Relate binary (`relate`, relatedb.ai), and for hosted runs the Diagrid CLI and Docker.

```bash
# Model. Without a key a deterministic stand-in answers (the tests use it; tokens are then not recorded).
export LA_MODEL=gemini-4-hydrogen GEMINI_API_KEY=...
# or the same Gemini model through fal.ai's OpenRouter endpoint (FAL_KEY, or FAL_KEY_B64 holding it base64-encoded):
# export LA_MODEL=gemini-4-hydrogen LA_MODEL_VIA=fal FAL_KEY=...

scripts/stack.sh                                  # Relate, Redis, Dapr, the simulated supplier, all on 127.0.0.1
python -m lookagain.harness --mode look_again     # one run, killed after line 123 was sent
python -m lookagain.harness --run mine --kill read:40 --kill after_send:90 --kill-on-restart --supplier-down 10
                                                  # kill wherever you like, again while it recovers, supplier down
python -m lookagain.harness --all --resume && python -m lookagain.score   # the four ways and the scoreboard
                                                  # --resume keeps every run that already finished with the same
                                                  # code, model and options, so a failure costs only the run it hit
# Strict fault suite requires a model and Nasiko. A missing witness fails the case.
scripts/nasiko.sh
export NASIKO_OTLP_ENDPOINT=http://127.0.0.1:4318/v1/traces NASIKO_URL=http://localhost:8080
python scripts/break_it.py                        # 18 named cases and ten random kill points
python -m lookagain.memory why <po> 131           # ask the run's memory through Relate's read-only MCP
python -m lookagain.web                           # operator console and live run on http://127.0.0.1:8700
python -m lookagain.replay s0-look_again          # check a run from its trace alone
python -m lookagain.safety stop                   # hold every order; resume with: python -m lookagain.safety resume
python -m pytest -q tests                         # LA_TEST_RELATE=1 adds the tests against a running Relate
```

- **The same runs on Diagrid Catalyst:** `diagrid login`, then `LA_TARGET=catalyst scripts/stack.sh` and put `scripts/catalyst.sh` in front of any harness command.
- **Nasiko:** `scripts/nasiko.sh` starts a self-hosted server; set `NASIKO_OTLP_ENDPOINT=http://127.0.0.1:4318/v1/traces NASIKO_URL=http://localhost:8080`.

To send model calls through Nasiko's LLM router and memory reads through its MCP gateway as well: `scripts/nasiko.sh converter`, `python -m lookagain.nasiko setup`, then `export LA_MODEL=gemini-4-hydrogen LA_MODEL_VIA=nasiko` (memory uses the gateway by itself once set up; `LA_MEMORY_VIA=direct` turns that off).

`scripts/fresh_clone_check.sh` runs every command above that needs no account, from a clean clone.

## Settings

Environment variables, all optional; nothing is read from a file except the generated ones named here. A run refuses to start when `LA_MODEL` names a model whose key is missing.

| Variable | Default | What it does |
|---|---|---|
| `LA_MODEL` | none | The model, e.g. `gemini-4-hydrogen`. Unset, or `stand-in`: the deterministic stand-in answers |
| `LA_MODEL_VIA` | direct | `fal` (fal.ai's OpenRouter endpoint) or `nasiko` (Nasiko's LLM router) |
| `GEMINI_API_KEY`, `FAL_KEY` or `FAL_KEY_B64`, `ANTHROPIC_API_KEY` | none | The key for the chosen way; `claude-*` models also need `pip install anthropic` |
| `LA_MODEL_RETRIES` | 1 | More tries after a failed or refused answer, before the stand-in answers |
| `LA_CREW` | 1 | `0` sends the model jobs without CrewAI. `CREWAI_DISABLE_TELEMETRY` and `CREWAI_TRACING_ENABLED` are always set to send nothing home |
| `LA_MAX_TOKENS_PER_RUN`, `LA_MAX_ORDERS_PER_MINUTE`, `LA_MAX_SUPPLIER_ERRORS` | 300000, 200, 3 | The automatic brakes: past one of them Stop is pressed |
| `LA_GRANT_TTL_S`, `LA_STOP_STALE_S` | from the policy, 5 | How long an approval lasts; how long the shared Stop switch may go unread before orders are held |
| `LA_TIME_SCALE`, `LA_HUMAN_SCALE`, `LA_WEEK_S` | 10, 360, 30 | How much shorter waits are, how much shorter people's waits are, and the seconds one supplier week lasts |
| `LA_RUN_TIMEOUT_S`, `LA_HELD_LIMIT_S`, `LA_OPERATOR_RESUME_S` | 2400, 900, 30 | When a run is given up, how long it may be held, and when the simulated operator presses Resume |
| `LA_KEEP_FINISHED`, `LA_KEEP_SINCE` | off | `1` keeps runs finished on earlier code when a batch goes on; results older than that epoch second are not kept |
| `LA_RUNS_DIR` | `runs/` | Where runs are written |
| `LA_WEB_HOST`, `LA_WEB_PORT` | 127.0.0.1, 8700 | The operator console |
| `LA_DISTRIBUTOR_URL` | `http://127.0.0.1:8701` | The simulated supplier |
| `NEO4J_URI`, `NEO4J_USERNAME`, `NEO4J_PASSWORD`, `NEO4J_DATABASE` | Relate on port 7687 | Another Bolt server. Without them the login comes from `runs/relate.auth`, which `scripts/stack.sh` creates (`LA_RELATE_AUTH_FILE` moves it) |
| `LA_RELATE_HTTP`, `LA_RELATE_MCP`, `LA_MEMORY_VIA` | ports 7474 and 7688, chosen by itself | Relate's HTTP and read-only MCP addresses; `direct` or `nasiko` for memory reads |
| `LA_TARGET`, `LA_DIAGRID_PROJECT`, `LA_DIAGRID_APP_ID`, `LA_STATE_STORE`, `LA_ARCHIVE_STORE` | local, `look-again`, `look-again`, `kvstore`, `kvstore` | Diagrid Catalyst instead of the local Dapr |
| `DAPR_GRPC_ENDPOINT`, `DAPR_HTTP_ENDPOINT`, `DAPR_API_TOKEN`, `DAPR_APP_ID` | set by `scripts/catalyst.sh` | The Catalyst connection |
| `DAPR_GRPC_PORT`, `DAPR_HTTP_PORT`, `DAPR_LOG_LEVEL` | 50001, 3500, `warn` | The local Dapr sidecar |
| `NASIKO_URL`, `NASIKO_OTLP_ENDPOINT`, `NASIKO_OTLP_HEADERS` | `http://localhost:8080`, none, none | The Nasiko server, where traces go, and extra headers for them (`key=value,key2=value2`) |
| `NASIKO_TOKEN`, or `NASIKO_USERNAME` and `NASIKO_PASSWORD`; `NASIKO_LLM_TOKEN`, `NASIKO_MCP_TOKEN` | from `runs/nasiko*` files | Logins; `scripts/nasiko.sh` and `python -m lookagain.nasiko setup` write the files |
| `NASIKO_DIR`, `NASIKO_REV` | `.nasiko`, a fixed commit | Where `scripts/nasiko.sh` keeps Nasiko, and which version |
| `LA_FAL_OPENAI_PORT`, `LA_FAL_OPENAI_FOR_NASIKO`, `LA_RELATE_MCP_FOR_NASIKO` | 8790, and the same ports on `host.docker.internal` | The converter, and how Nasiko's containers reach it and Relate |
| `LA_WORKFLOW_VERSION` | current | `1` starts the old workflow code, for the upgrade run |
| `LA_TEST_RELATE` | off | `1` adds the tests against a running Relate |
| `ELEVENLABS_API_KEY`, `LA_NARRATOR` | none | Only to read changed narration lines again (`scripts/voice.py`) |

## Prior work and what is new


Looking an order up before resending it is not new: Cloudflare Workflows documents it as a rule, and [Keystone](https://github.com/YajatGupta07/Keystone) implements it after a crash, together with voiding approvals whose facts changed. Kiran Prakash's article on martinfowler.com re-checks one SKU's price against a 5 % ceiling.

Look Again does both inside a hosted durable-execution engine, re-checks a 161-line approved PO line by line against what each approval allows (inside the variance: go ahead and report; outside: one card that can split to a second supplier), and measures this against three other ways on the same crash. The full comparison, with sources: [docs/prior-art.md](prior-art.md).

## Dependencies and permissions


- **Dependencies:** every Python package at one version (`requirements.txt`, and `constraints.txt` for what they bring in); Rulegate (pinned to a commit; it brings the embedded Relate package `relate-db`), Diagrid Catalyst and CLI, Dapr 1.17 binaries and the `dapr` 1.19 Python SDK, Relate and the Neo4j Python driver, Nasiko (self-hosted with Docker Compose, or Nasiko Cloud), Gemini (directly, or through fal.ai's OpenRouter endpoint), Redis, FastAPI, uvicorn, httpx.
- **Pictures, voice and video:** the bike picture (`demo/img/ebike.jpg`) was generated with FLUX1.1 [pro] Ultra through fal.ai, then split into parts with Seedream through fal.ai (model and prompts in [`demo/img/parts/source.json`](../demo/img/parts/source.json)); the narration is an ElevenLabs voice (`scripts/voice.py`), so it is spoken by a computer; icons are drawn in the code; fonts are the system's. There is no music.
- **What leaves the machine:** with a model key, the text below goes to Gemini (directly or through fal.ai); with Catalyst or Nasiko set up, the run's history and traces go there. Nothing else does, and the browser app sends nothing: its order stays in the browser until **Start over** clears it. Delete `runs/<run>` to remove a local run.
- **What the model sees:** three kinds of text:
  - the PO lines with part number, quantity and the offers' price, stock and packaging (to pick an offer and give a short reason);
  - a changed line with its approval, the new offer, the options code wrote and earlier answers on that line (to word the manager's card);
  - and a supplier's acknowledgement note with its line number and quantity (to read the confirmed price).
  - The acknowledgement reader and the card writer may also see what their one tool returns: parts-list lines of the same PO found in Relate.
  - Keys never go into a prompt.
- **Permissions:** the only tool is `search_memory`, a read-only search of the run's parts list through Relate's MCP server, which can only read; the PO it searches is set by code, not by the model.
  - No agent can order, approve, write a record or change a card's options; every answer is checked by code before it is used.
  - Keys and endpoints come from environment variables; none are in the repository.

## Layout


```text
lookagain/   workflow.py (Dapr workflow)  activities.py  rules.py (Rulegate's checks)  target.py (local or Catalyst)  graph.py (Relate)
             safety.py (Stop, breakers)  replay.py (check a run from its trace)  decide.py (the re-check rule of ways 2 and 3)
             memory.py (read-only MCP)  nasiko.py  trace.py (spans)  model.py (Gemini, direct, via fal.ai or Nasiko's router)
             crew.py (the CrewAI agents)  fal_openai.py (an OpenAI-format front for fal.ai, for Nasiko's router)
             distributor.py (simulated supplier)  harness.py (crash runs)  score.py  web.py  bom.py  config.py
             attacks.py (tries to cheat it)  whatif.py (a run's decisions without one rule)  stops.py (Stop, measured)
web/static/  operator console; inbox.html (the manager's phone inbox)
demo/        the browser app (index.html), the recorded walkthrough and the step-by-step page; run data from scripts/build_demo.py; parts art from scripts/layer_parts.py + build_parts.js
video/       demo walkthrough rendered by scripts/make_recovery_video.js, narration by scripts/voice.py
scripts/     verify.sh (every check, one command)  stack.sh  catalyst.sh  nasiko.sh  build_demo.py  layer_parts.py  build_parts.js  voice.py  make_recovery_video.js  break_it.py  exam.py  export_records.py  pack_records.py  fresh_clone_check.sh
exams/       blind test sets for the model, with labels, answers and scores
runs/        recorded runs: result.json  trace.jsonl  catalyst.json  nasiko.json  scoreboard.json  break_it.json
             relate.json  rulegate.json  crewai.jsonl (each service's own record of the run)
records/     every break_it and recovery-1 run, packed (scripts/pack_records.py)
policy/      purchasing.md (the rules, for people)  purchasing.json (the same rules, for Rulegate)
components/  pubsub.yaml  statestore.yaml (Dapr pub/sub and workflow state for a local run; on Catalyst the project's managed components)
ruff.toml    the lint rules CI checks
tests/       test_basics.py  test_services.py  test_breaks.py  test_rules.py  test_place_order.py  test_safety.py  test_score.py  test_attacks.py  test_demo_data.py  test_demo_parts.py  test_readme_numbers.py  test_no_secrets_in_tree.py
docs/        results.md  attacks.md  cracks.md  run-it.md  how-it-works.md  background.md  prior-art.md
```

MIT licence.
