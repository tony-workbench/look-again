# Run it

The recorded runs need nothing but Python. A new run needs the services below. Installing them, ports and trouble: [LOCAL_DEV.md](../LOCAL_DEV.md). What each service sees and keeps: [services-and-data.md](services-and-data.md). Which file does what: [layout.md](layout.md).

## Check the recording offline

From a checkout with Python 3.11 to 3.13. Nothing here needs an account or a running service.

```bash
python -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
python -m lookagain.replay s0-look_again --nasiko-saved --supplier-saved
```

Expect 3,363 trace records, 326 decisions made again with none different, and 162 supplier orders with no discrepancy. The control below **should exit with code 1** and name both display orders:

```bash
python -m lookagain.replay s0-plain --supplier-saved
```

The supplier check compares the saved receipts with what the buyer sent and looked up. It cannot see a change made to every saved copy at once.

**All checks:** `scripts/verify.sh --quick` for the tests and linters, `scripts/verify.sh` for everything. The last line says `ALL CHECKS PASSED` when every check ran, or `PARTLY CHECKED` with what was left out.

## See the demo

- [The browser app](https://tony-workbench.github.io/look-again/demo/): place an order, pull the plug, come back. All of it runs in the browser.
- [The recorded walkthrough](https://tony-workbench.github.io/look-again/demo/walkthrough.html): the main run in ten pictures.
- [The film](https://tony-workbench.github.io/look-again/demo/watch.html): one visit to the browser app, with chapters.
- [Step by step](https://tony-workbench.github.io/look-again/demo/live.html): the same run in eleven steps, and a map of the workflow. Each step names the service it ran on and one record that service holds.

On your own machine: `python -m http.server -d demo`, then [localhost:8000](http://localhost:8000/). Pictures of every page and state: [screens.md](screens.md).

The numbers on these pages (`demo/data/`) were written by `scripts/build_demo.py` from the recorded runs in `runs/` and from Relate. The commit, the machine and the date of that build were not recorded.

Two recorded runs show the approvals at work:

- **Automatic Stop.** In [`break-09`](../runs/break-09/result.json) repeated supplier errors pressed Stop. The new worker stayed stopped until a person pressed Resume.
- **A higher confirmed price.** In [`break-12`](../runs/break-12/result.json) the supplier confirmed USD 0.1944 per piece against an approved USD 0.18. The manager asked it to bill the approved price.

## Run it live

1. `scripts/stack.sh up` starts Relate, Redis, Dapr and the simulated supplier.
2. `python -m lookagain.web` starts the console.
3. Open [the live view](http://127.0.0.1:8700/demo/live.html?live), press **Start the run**, then **Pull the plug**. The worker is killed right after its next order goes out.

It takes four to five minutes. To break at the recorded point, open **Options** and tick **Break after sending line 123** first. **Stop every order** holds the run until **Resume**. To answer yourself on a phone: [how-it-works.md §7.5](how-it-works.md#75-answering-on-a-phone).

On Diagrid Catalyst: `diagrid login`, `LA_TARGET=catalyst scripts/stack.sh up`, then `scripts/catalyst.sh python -m lookagain.web`.

### Check it is up

- `scripts/stack.sh status` asks each service a real question.
- `http://127.0.0.1:8700/health` answers for the console, `http://127.0.0.1:8701/health` for the supplier.
- `scripts/stack.sh doctor` says what the machine lacks.

What to do when one is not: [LOCAL_DEV.md](../LOCAL_DEV.md#when-something-does-not-work). A local Dapr that no longer hands out work after a kill has to be started again: `scripts/stack.sh restart-dapr`, then start the worker again.

## Run everything

```bash
# Model. Without a key a stand-in with fixed rules answers.
export LA_MODEL=gemini-4-hydrogen GEMINI_API_KEY=...
# or the same model through fal.ai:
# export LA_MODEL=gemini-4-hydrogen LA_MODEL_VIA=fal FAL_KEY=...
# or Claude through the `claude` program signed in here (`claude auth login`), without a key:
# export LA_MODEL=claude-sonnet-5-6 LA_MODEL_VIA=claude-cli

scripts/stack.sh up                               # everything on 127.0.0.1; also: down, restart-dapr, status, doctor, seed, reset
python -m lookagain.harness --mode look_again     # one run, killed after line 123 was sent
python -m lookagain.harness --run mine --kill read:40 --kill after_send:90 --kill-on-restart --supplier-down 10
python -m lookagain.harness --all --resume && python -m lookagain.score    # the four ways and their table
python -m lookagain.memory why <po> 131           # ask the run's memory
python -m lookagain.safety stop                   # hold every order; then: python -m lookagain.safety resume
python -m lookagain.forget <run>                  # what this machine keeps of a run; --apply deletes it
python -m pytest -q tests                         # LA_TEST_RELATE=1 adds the tests on a real, temporary Relate
```

`--resume` keeps every run that finished with the same code, model and options.

**Nasiko**, for the traces:

```bash
scripts/nasiko.sh                                 # a self-hosted server; needs Docker
export NASIKO_OTLP_ENDPOINT=http://127.0.0.1:4318/v1/traces NASIKO_URL=http://localhost:8080
python -m lookagain.nasiko <run>                  # read a trace back, with a link to it
```

**Model calls and memory reads through Nasiko:**

```bash
scripts/nasiko.sh converter                       # reads FAL_KEY from the environment or .env; a claude-* LA_MODEL needs no key
python -m lookagain.nasiko setup --apply          # without --apply it only shows what it would register
export LA_MODEL=gemini-4-hydrogen LA_MODEL_VIA=nasiko
```

The pinned model is `LA_MODEL` at the time of `setup`: to change it, start the converter and run `setup --apply` again with the new one.

Nasiko refuses to call private addresses, and Relate on this machine is one. `LA_NASIKO_PRIVATE_MCP=1 scripts/nasiko.sh` lifts that; otherwise memory reads go straight to Relate.

**Fault runs and exams.** They need a model and Nasiko, and cost money:

```bash
python scripts/break_it.py --list                 # 29 cases; also --only, --random, --max-calls, --resume
python scripts/recovery_exam.py exams/<set>       # a set of blind crash cases, each run once
python scripts/exam.py exams/<set>                # a model exam; --score-only asks nothing
python scripts/exam_labels.py new exams/<set>     # start a new blind set
```

- `--max-calls` counts the model calls of this command only, also with `--resume`.
- `break_it.py` and `recovery_exam.py` do not start when today's tokens (`LA_MAX_TOKENS_PER_DAY`) are too few for the runs still to make; they reckon 50,000 a run.
- A second batch of the same kind, or a second exam of the same set, is refused while the first one runs.
- A batch that is not whole writes `<name>.partial.json` and leaves the last whole result as it is.
- `recovery_exam.py` notes each case in `runs/exam-cases/` before it starts. A case that was cut or ran out of time after it began counts as `FAIL` and is not run again. A set that was started goes on only with `--resume`, and its result names every session it took.

**Without a key,** on this machine with the stand-in: `python scripts/local_faults.py --out faults.json` runs every named fault, the same with `--only 9 --repeat 20` runs one of them 20 times more, `python scripts/response_times.py --out times.json` measures the console and the supplier with no run, one and three.

How sets are made, labelled and closed: [exams/README.md](../exams/README.md), [LABELLING.md](../exams/LABELLING.md), [MISSES.md](../exams/MISSES.md), [AGENTS.md](../exams/AGENTS.md).

**Catalyst's archive:** `scripts/catalyst.sh python scripts/catalyst_archive.py` with `list`, `check <instance>`, `upload` or `purge`. The last two only show what they would do until `--apply`.

**A clean clone:** `scripts/fresh_clone_check.sh` runs every step above that needs no account and no running service. **Publishing:** [RELEASE.md](../RELEASE.md).

### Run a test on older code

Use a clone of its own. The tests import from the folder they are in, so check where the package came from:

```bash
git clone . ../look-again-old && cd ../look-again-old && git checkout <commit>
python -c "import lookagain; print(lookagain.__file__)"     # must be inside look-again-old
python -m pytest -q tests -k <name>
```

## Things for a person to try

Nobody has filled this in yet: **not run**.

| Try this | Result | Problems | Next step |
|---|---|---|---|
| Console: start a run, pull the plug, watch it finish | | | |
| Console: Stop during the orders, wait a minute, Resume | | | |
| Phone inbox: sign, answer line 131, reload the page | | | |
| Phone inbox: turn the phone's network off and on | | | |
| Public page: upload your own list, order it, start over | | | |

## Settings

Environment variables, all optional. Python reads them from the shell only, never from a file. The one command that opens a key file is `scripts/nasiko.sh converter`: it reads `.env`, or the file `LA_ENV_FILE` names. For every other command, load `.env` into the shell first:

```bash
set -a; . ./.env 2>/dev/null; set +a      # errors are hidden: they could print a key
```

A run refuses to start when `LA_MODEL` names a model whose key is missing.

**All recorded runs, and the exams up to blind-17, were made with Gemini** (`gemini-4-hydrogen`). A score made with another model stands apart from theirs and is never added to them.

| Variable | Default | What it does |
|---|---|---|
| `LA_MODEL` | none | The model, e.g. `gemini-4-hydrogen`. Unset, or `stand-in`: the deterministic stand-in answers |
| `LA_MODEL_MATCH`, `LA_MODEL_READ_ACK`, `LA_MODEL_ASK_CARD`, `LA_MODEL_REPLAN`, `LA_MODEL_READ_STATUS`, `LA_MODEL_READ_OPEN` | `LA_MODEL` | Another model for one job: matching lines, reading an acknowledgement, a changed line's card, a late part's card, reading a supplier's status, reading what a note still asks |
| `LA_MODEL_VIA` | direct | `fal` (fal.ai's OpenRouter endpoint), `nasiko` (Nasiko's LLM router) or `claude-cli` (the `claude` program signed in on this computer, paid by its subscription) |
| `CLAUDE_BIN` | `claude` on the PATH | Where that program is |
| `LA_CLAUDE_STOP_AT` | 1 | The share of the subscription's limit at which calls stop, e.g. `0.9` to leave a tenth for other work |
| `GEMINI_API_KEY`, `FAL_KEY` or `FAL_KEY_B64`, `ANTHROPIC_API_KEY` | none | The key for the chosen way |
| `LA_MODEL_RETRIES` | 1 | More tries after a failed or refused answer, before the stand-in answers |
| `LA_CREW` | 1 | `0` sends the model jobs without CrewAI. `CREWAI_DISABLE_TELEMETRY` and `CREWAI_TRACING_ENABLED` are always set to send nothing home |
| `LA_MAX_TOKENS_PER_DAY` | 3000000 | Model tokens all runs together may use in one UTC day; past it Stop is pressed |
| `LA_MAX_TOKENS_PER_RUN`, `LA_MAX_ORDERS_PER_MINUTE`, `LA_MAX_SUPPLIER_ERRORS` | 300000 tokens, 200 orders, 3 calls | The automatic brakes: past one of them Stop is pressed |
| `LA_GRANT_TTL_S`, `LA_STOP_STALE_S` | from the policy (72 h), 5 s | How long an approval lasts; how long the shared Stop switch may go unread before orders are held |
| `LA_TIME_SCALE`, `LA_HUMAN_SCALE`, `LA_WEEK_S` | 10 times, 360 times, 30 s | How much shorter waits are, how much shorter people's waits are, and the seconds one supplier week lasts |
| `LA_RUN_TIMEOUT_S`, `LA_HELD_LIMIT_S`, `LA_OPERATOR_RESUME_S` | 2400 s, 900 s, 30 s | When a run is given up, how long it may be held, and when the simulated operator presses Resume |
| `LA_KEEP_FINISHED`, `LA_KEEP_SINCE` | off | `1` keeps runs finished on earlier code when a batch goes on; results older than that epoch second are not kept |
| `LA_RUNS_DIR` | `runs/` | Where runs are written |
| `LA_SECRETS_DIR` | `runs/secrets/` | Where the Python code keeps the logins it makes; the shell scripts always use `runs/secrets/` |
| `LA_WEB_HOST`, `LA_WEB_PORT` | 127.0.0.1, 8700 | The operator console |
| `LA_WEB_CERT`, `LA_WEB_CERT_KEY` | none | A certificate file and its key file: the console then speaks HTTPS, for the phone link on a network you do not trust |
| `LA_DISTRIBUTOR_URL` | `http://127.0.0.1:8701` | The simulated supplier |
| `NEO4J_URI`, `NEO4J_USERNAME`, `NEO4J_PASSWORD`, `NEO4J_DATABASE` | Relate on port 7687 | Another Bolt server. Without them the login comes from `runs/secrets/relate.auth`, which `scripts/stack.sh` creates (`LA_RELATE_AUTH_FILE` moves it) |
| `LA_RELATE_HTTP`, `LA_RELATE_MCP`, `LA_MEMORY_VIA` | ports 7474 and 7688, chosen by itself | Relate's HTTP and read-only MCP addresses; `direct` or `nasiko` for memory reads |
| `LA_TARGET`, `LA_DIAGRID_PROJECT`, `LA_DIAGRID_APP_ID`, `LA_STATE_STORE`, `LA_ARCHIVE_STORE` | local, `look-again`, `look-again`, `kvstore`, `kvstore` | Diagrid Catalyst instead of the local Dapr |
| `DAPR_GRPC_ENDPOINT`, `DAPR_HTTP_ENDPOINT`, `DAPR_API_TOKEN`, `DAPR_APP_ID` | set by `scripts/catalyst.sh` | The Catalyst connection |
| `DAPR_GRPC_PORT`, `DAPR_HTTP_PORT`, `DAPR_LOG_LEVEL` | 50001, 3500, `warn` | The local Dapr sidecar |
| `NASIKO_URL`, `NASIKO_OTLP_ENDPOINT`, `NASIKO_OTLP_HEADERS` | `http://localhost:8080`, none, none | The Nasiko server, where traces go, and extra headers for them (`key=value,key2=value2`) |
| `NASIKO_TOKEN`, or `NASIKO_USERNAME` and `NASIKO_PASSWORD`; `NASIKO_LLM_TOKEN`, `NASIKO_MCP_TOKEN` | from the `runs/secrets/nasiko*` files | Logins; `scripts/nasiko.sh` and `python -m lookagain.nasiko setup --apply` write the files. A login given here is used instead of the file, so it can stay in the macOS keychain: `NASIKO_USERNAME=admin NASIKO_PASSWORD="$(security find-generic-password -s look-again-nasiko -w)" python -m lookagain.nasiko <run>`. `NEO4J_PASSWORD` works the same way |
| `NASIKO_DIR`, `NASIKO_REV` | `.nasiko`, a fixed commit | Where `scripts/nasiko.sh` keeps Nasiko, and which version |
| `LA_FAL_OPENAI_PORT`, `LA_FAL_OPENAI_FOR_NASIKO`, `LA_RELATE_MCP_FOR_NASIKO` | 8790, and the same ports on `host.docker.internal` | The converter, and how Nasiko's containers reach it and Relate |
| `LA_FAL_OPENAI_MAX_TOKENS`, `LA_FAL_OPENAI_PER_MINUTE` | 8000 tokens, 120 calls | The most answer tokens one call to the fal converter may ask for, and how many calls it takes a minute |
| `LA_RUN_TYPE` | set by the code | What a run is for (`recorded`, `fault`, `live`, `check`, `exam`), written into its trace |
| `LA_WORKFLOW_VERSION` | current | `1` starts the old workflow code, for the upgrade run |
| `LA_PORT_OFFSET` | 0 | Added to every default port of `scripts/stack.sh`, so a second checkout can run its own stack beside the first |
| `LA_REDIS_PORT`, `LA_PLACEMENT_PORT`, `LA_SCHEDULER_PORT` | 6380, 50005, 50006 | One port at a time, when only that one is taken |
| `DAPR_BIN` | `~/.dapr/bin` | Where the Dapr programs are, when `scripts/pins.py install dapr` did not put them in `.tools/bin` |
| `LA_NASIKO_PRIVATE_MCP` | 0 | `1` lets a self-hosted Nasiko reach Relate on this machine, which its address check otherwise refuses |
| `LA_ENV_FILE` | `.env` | The key file `scripts/nasiko.sh converter` reads; it must be readable by you only |
| `CHROME` | Playwright's copy, else one on the PATH | The Chromium the headless page checks and the picture scripts use |
| `LA_TEST_RELATE` | off | `1` adds the tests in `tests/test_core_relate.py`; they start a temporary Relate themselves and need `relate` on the PATH |
| `ELEVENLABS_API_KEY`, `LA_NARRATOR` | none | Only to read changed narration lines again (`scripts/voice.py`) |

## Versions

| Program | Version | Where it is fixed |
|---|---|---|
| Python | 3.11 to 3.13; CrewAI does not install on 3.14 | CI runs all three |
| Relate | 1.5.0 | `scripts/pins.py` |
| Dapr | 1.17.21 | `scripts/pins.py` |
| Redis | 8.12.1 used | Not fixed |
| Dapr SDK, CrewAI, Neo4j driver | 1.19.0, 1.15.50, 6.4.1 | `requirements.txt` |
| FastAPI, uvicorn, httpx | 0.165.2, 0.54.0, 0.28.1 | `requirements.txt` |
| Rulegate | One commit | `requirements.txt` |
| Nasiko | One commit | `scripts/nasiko.sh` |
| Docker, Diagrid CLI | Not recorded | Not fixed |

These are the versions of 2026-12-22. The runs of 2026-12-09 did not record theirs, except Dapr (1.17). Older versions were not tried.

## Pictures, voice and film

- **The bike** (`demo/img/ebike.jpg`) was made with FLUX1.1 [pro] Ultra through fal.ai (`fal-ai/flux-pro/v1.1-ultra`, 16:9, one image, scaled to 1800 px). Prompt: "Clean studio product illustration of a modern commuter electric bicycle, exact side view facing right, whole bike in frame with margin, matte dark grey aluminium frame, integrated battery pack on the down tube, small LCD display at the centre of the handlebar, mid-drive motor at the crank, black tires, rear rack, front and rear fenders, disc brakes, chain, kickstand, plain warm off-white background, soft shadow under the wheels, crisp precise lines, high detail, no text, no logo, no people".
- **Its parts** were cut out with Seedream through fal.ai; model and prompts are in [`source.json`](../demo/img/parts/source.json).
- **The voice** is a computer's, from ElevenLabs (`scripts/voice.py`). There is no music.
- **Icons**, the bike's display and the mouse pointer of the film are drawn in the code. The type is Figtree, with its licence in `demo/shared/fonts/`.
- **The supplier letters** in the browser app are test letters from the exam set `exams/blind-22`, word for word (`scripts/demo_letters.py`).

To record the film again after a change to the browser app:

```bash
python scripts/voice.py                    # only when a line in video/narration.json changed; shows its price first
node scripts/make_recovery_video.js --try  # goes through every step in a minute, writes nothing
node scripts/make_recovery_video.js        # records one visit in one tab; needs ffmpeg
python scripts/voice.py check              # speech to text against the captions; shows its price first
python scripts/check_film.py               # reads frames back, checks sound and chapters; writes video/notes.md
```

[`video/notes.md`](../video/notes.md) has the shot list, the page version and what the check found.
