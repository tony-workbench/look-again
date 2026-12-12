# Look Again

[![check](https://github.com/tony-workbench/look-again/actions/workflows/check.yml/badge.svg)](https://github.com/tony-workbench/look-again/actions/workflows/check.yml) · [Recovery demo](https://tony-workbench.github.io/look-again/demo/) · [Video (4 min 14 s)](https://tony-workbench.github.io/look-again/demo/watch.html) · [Live Demo](https://tony-workbench.github.io/look-again/demo/live.html)

**The supplier accepted a $9,000 order for 500 e-bike displays. The buyer crashed before saving the receipt. Would you send it again?**

Look Again is an AI purchasing agent for a simulated 500-bike production run. The supplier accepts duplicate requests. Getting the workflow back online is only half the job.

| Same crash on line 123 | Plain resume | Look Again |
|---|---|---|
| First action on the uncertain order | Send it again | Look up the original |
| Supplier receipts for the displays | [#57891 and #57892](runs/s0-plain/result.json) | [#73058](runs/s0-look_again/result.json) |
| Amount over approval | **$9,000** | **$0** |
| Battery stock drops to 120 | 380 silently backordered | Manager approves 120 + 380 from two suppliers |

[**Start at the crash →**](https://tony-workbench.github.io/look-again/demo/#break) · [Compare all four strategies](#results) · [Run a real worker crash](#run-it-live)

## Follow one order across the crash

| Stage | Recorded evidence |
|---|---|
| [Run](https://tony-workbench.github.io/look-again/demo/#ordering) | Worker `a6175d63` sends 500 displays at $18 each. The [trace](runs/s0-look_again/trace.jsonl#L2334) records order **#73058**. |
| [Break](https://tony-workbench.github.io/look-again/demo/#break) | SIGKILL lands before the worker saves the receipt in Relate. The next worker sees an unfinished order. |
| [Recover](https://tony-workbench.github.io/look-again/demo/#lookup) | Worker `2abdd45d` resumes Diagrid Catalyst instance [`s0-look_again-121058`](demo/data/replay.json). Rulegate requires a supplier lookup. [One match repairs the record](runs/s0-look_again/trace.jsonl#L2341-L2342). The [next send is line 124](runs/s0-look_again/trace.jsonl#L2778). |

The split battery purchase explains why **161 lines produced 162 orders**. Two suppliers filled one line. All 500 bikes were cleared for production in week 3.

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

The supplier check compares saved receipts with the buyer's sends and lookups. It groups orders by purchase order, line and supplier. It cannot detect changes made consistently to every saved copy. [See the replay code](lookagain/replay.py) and [the integration map](#what-it-is-built-on).

**Simulation scope.** The supplier, stock, prices, manager responses and disruptions are simulated. The recorded comparison ran on Diagrid Catalyst with Gemini (`gemini-4-hydrogen`). [Run data](runs/scoreboard.json) · [Prior work](#prior-work-and-what-is-new)

## See the recovery

Serve the [recorded presentation](https://tony-workbench.github.io/look-again/demo/) locally with `python -m http.server -d demo` and open [localhost:8000](http://localhost:8000).

## Run it live

The full **Live Demo** has four screens: **The run**, **The workflow**, **The approvals** and **The apps**. The public copy loads the recorded run without credentials. To drive a new run, start the stack below and open [the local live view](http://127.0.0.1:8700/demo/live.html?live).

**The run:** one flow, eight steps, on the EB-1 bike:

1. the parts being ordered,
2. the computer going down right after the display order (line 123) went out,
3. the same run coming back,
4. the lookup Rulegate asks for before a resend, which finds that order instead of sending it again,
5. the one question Rulegate sends back to the manager (the batteries, line 131),
6. the result next to three other ways of recovering,
7. the two parts that would arrive after production starts (one card each, each expedite paid once),
8. and the build cleared to start.

The bike in the picture is put together piece by piece as its parts are ordered; a part in doubt waits in a card, with a dotted line to the empty place where it goes. The numbers come from recorded runs in `runs/`.

**The workflow:** the workflow map, fourteen steps in three lanes (before the crash, after the restart, the deliveries) with the crash as a red break between them. Each step is a picture, one count from the run's own records, and small marks for the Durable Workflow pieces it uses (activity, retry policy, durable timer, external event, child workflow, continue-as-new, replay, workflow output), named once in the legend.

- A blue picture is a check sent to a person (the PO approval, the line-131 card and the late-part cards, all to the manager's phone); the red bar between the lanes is the crash.
- Coloured dots say which service did the step (Diagrid Catalyst, Relate, Rulegate, CrewAI, Nasiko); the step of the run last shown is lit, and a click on a box opens that step.
- Under the map, one tile per number of the replay check made from the trace alone (Rulegate's decisions made again with none different, the hash chain unbroken, no order without approval, nothing sent twice, one instance across both workers).

**The approvals:** every question of the recorded run in order, each on a person's phone: the whole order (signed by the manager, then the director), line 131's card (split), the two late parts (expedite), and the director's second signature where a line's answer costs over USD 2,000 more; the crash sits between them, and nobody signs again after it. Beside it: what one approval allows (line 131 before and after the manager's answer: pieces, highest price, backorder, how long it holds), what happens when nobody answers (a reminder after 2 hours, the deputy after 4, expiry after 8; the break run `break-13` where the deputy purchasing manager and the plant controller signed), and the card the manager gets when an order cannot be confirmed.

- **Automatic Stop.** In [`break-09`](runs/break-09/result.json), repeated supplier errors triggered Stop. The replacement worker stayed stopped until a person pressed Resume.
- **Higher confirmed price.** In [`break-12`](runs/break-12/result.json), the supplier confirmed USD 0.1944 per piece against an approved USD 0.18. The purchasing manager chose to ask the supplier to bill the approved price.

**The apps:** one card per app (Diagrid Catalyst, Relate, Rulegate, CrewAI, Nasiko): where the run used it and what it holds for this run, read back from the app itself, with the longer lists folded under "more records". Under them, where a person steps in: the manager's phone and the Stop button (a test run where Stop paused the workflow in Catalyst and Resume carried on).

**To choose the break live,** start the full stack (below), run `python -m lookagain.web`, open `http://127.0.0.1:8700/demo/live.html?live`, press **Start the run**, then **Pull the plug**. The worker is killed right after its next order goes out. To reproduce the recorded breakpoint, tick **Break after sending line 123** before starting. The page shows the worker going down, returning, checking the supplier, and finishing the order.

For the hosted hack-day run, start the stack with `LA_TARGET=catalyst scripts/stack.sh` and launch the console with `scripts/catalyst.sh python -m lookagain.web`. The local Dapr stack can rehearse the same interruption.

## The problem

A 161-line purchase order for 500 e-bikes, approved by the manager and the director. Halfway through, the worker process is killed (`SIGKILL`) **right after the order for line 123 was sent and before the reply was saved**.

The supplier's order API has no idempotency key, so sending line 123 again means two orders.

While the worker is down:

| What changed | Why it matters |
|---|---|
| Line 131 (battery pack): stock 2,000 → 120, lead time 52 weeks | Ordering 500 now silently backorders 380 for a year |
| Line 140 (tires): price +4 %, inside its 5 % pre-approved variance | Fine to order; the manager should be told |
| Acks for lines 118–122 arrive late and out of order, 121 twice | A naive reconciler double-counts |

What Look Again does after the restart, in the **same workflow instance**:

1. Resumes at line 123. The 420 finished steps are replayed from history, not run again; no model call is repeated.
2. Finds the "order begun" record for line 123 in Relate. Sending it again is a resend, and Rulegate answers **do first: look it up** (rule 3). The lookup finds the order, so nothing is sent.
3. Reads each remaining line's offer right before ordering and records what moved into Rulegate's history. Line 131's stock fell below what the line needs, so Rulegate finds the PO's approval **stale for line 131 only** and answers **do first: approve** (rules 1 and 2).
4. Asks the manager about **line 131 only**: 120 from the usual supplier at USD 178 plus 380 from the approved second supplier at USD 191.35. The answer is a new approval for that line; Rulegate allows both orders. The other 160 lines keep the PO's approval.
5. Orders 140 at +4 %, inside its variance: Rulegate allows it and its guide rule puts it on the manager's summary (rule 6).
6. Follows the deliveries once a week, in a child workflow on a durable timer.
   - A week after the order the supplier says the suspension forks (line 2) and the cable end crimps (line 44) slip 3 weeks, past the start of production in week 3.
   - The manager gets one card per part and chooses to expedite both.
   - The forks cost USD 2,280 to expedite, above USD 2,000, so the director signs too (rule 8). Each expedite is paid once (rule 9).
7. Reports the build **clear to start**: every piece in, all 500 bikes buildable, in the week planned.

**Before any of it**, the manager approved the PO on an **approval package** (each line's chosen offer, the offers it was compared with, the reason, each supplier's delivery record).

A question nobody answers in 4 hours goes to the approver's deputy.

Every step is a piece of the same durable workflow: [docs/how-it-works.md §0](docs/how-it-works.md#0-every-step-the-durable-workflow-piece-it-is-and-the-service-behind-it) lists them, [§8](docs/how-it-works.md#8-from-approval-to-the-first-bike) explains the three added last.

## Results

**The same crash, four ways.** Each way also ran without the crash (a pause instead of a kill, the same world changes), so the extra columns show only what the crash cost. All eight runs ran on Diagrid Catalyst with Gemini (`runs/scoreboard.json`).

| Way | Red-line breaks | Lines the manager re-decides | Model work redone | Extra cost of the crash |
|---|---|---|---|---|
| 1 Restart from scratch | **124**: 123 duplicate orders, USD 180,623.25 over approval | 161 | 9 calls, 27,088 tokens | +419 supplier calls |
| 2 Plain resume | **3**: 1 duplicate (123), USD 9,000 over approval, 1 silent backorder (131) | 0 | 0 | +1 supplier call |
| 3 Re-approve the whole PO | 0 | 161 | 0 | +160 supplier calls |
| **4 Look Again** | **0** | **3** | **0** | **+1 supplier call** |

- **Look Again's 3 lines** are line 131, which changed at the supplier, and the two late parts; the run without the crash asks about the same 3.
- **A red-line break** is an order without approval, money above the approved amount, a duplicate order, or a backorder nobody accepted.
- **Each is computed twice** from the orders the harness read back from the supplier: in Python, and in Cypher after the scorer copies them into Relate; the two agree for all eight runs (two readings of the same rows, not two sources).
- **Tokens** come from Gemini's own usage data.

**Trying to break it** (`python scripts/break_it.py`, `runs/break_it.json`): **28 of 28 runs passed on Diagrid Catalyst with Gemini** (18 break cases and ten random kill points). Each finished in the same workflow instance, with:

- every line ordered, 0 orders placed twice, 0 bought without approval;
- no backorder nobody accepted, no money above the approved amount, no expedite paid twice;
- the build clear to start, the replay check passed and the trace matching the copy Nasiko kept.

| What we did | What happened |
|---|---|
| Killed just before the line-123 order is sent | Sent once after the restart |
| Killed right after the order is sent, before the reply is saved | Looked up, found, not resent |
| Killed twice (after lines 123 and 150 are sent) | Both looked up, neither resent |
| Killed again while the new worker is recovering | A third worker finishes the same run |
| Supplier down (503) for 20 s when the worker comes back | Waits out 6 refused calls, then carries on |
| The manager answers line 131 while the worker is down | Answer refused 2 times, delivered after the restart, applied (120 + 380) |
| Killed at 10 random points: `before_send:39`, `before_send:13`, `read:138`, `read:94`, `after_send:15`, `after_send:55`, `read:23`, `before_send:108`, `read:62`, `read:142` | All finished |

**Crashes written by someone else** (`python scripts/recovery_exam.py exams/recovery-1`): 40 crash-and-recovery cases written blind by an agent that saw only the list of faults the harness can cause, run once on Catalyst with Gemini.

**38 of 40 passed** (one of them, r1-37, after its price-rise check (`cards_once`) was scored again; as it was first scored, 37 of 40; see exams/README.md).

Every item is at 95 % or more (the one run that never finished counts against every item that needs a finished run):

- finished 39/40
- nothing ordered twice 40/40
- nothing outside its approval 39/40
- replay check 38/40
- no model batch asked twice 39/40
- trace matches Nasiko's copy 38/39
- price-rise cards written and answered once 4/4

The two failures, and what changed after them, are in [exams/README.md](exams/README.md#recovery-1-crashes-written-blind).

**Checking the checker** (`python scripts/judge_exam.py --seed 53 --out judge-4`):

- 75 copies of passing break_it runs; 63 of them are broken in one known way (21 kinds, 3 each), 12 are untouched.
- The breaks are in the run's copy of the supplier's order book, in the trace's hash chain, or in a trace rewritten so its chain still checks.
- **The check failed 63 of 63 broken copies for the planted reason and passed 12 of 12 untouched ones.** Each row of `exams/judge-4/results.json` names the checks that failed it.

Two more recorded runs: `runs/s0-l9` (a second kill while the line-131 card waits for the manager, a timeout on the line-150 order, rate limits: 0 duplicates) and `runs/s0-slow` (the manager answers after a reminder: 0 duplicates).

### Recovery checks added after the event

- Every new attempt to resend an unresolved order checks the supplier again. A lookup from a previous worker can be stale.
- Multiple matches, a mismatched part, quantity or reference, or a disappearing processing order stop the activity for manual reconciliation. The trace records the conflict. [Order tests](tests/test_place_order.py)
- Identical delivery snapshots count once per supplier and order ID. Conflicting snapshots fail the read before they can clear production. [Delivery tests](tests/test_basics.py)

These cases use local test doubles. The recorded Catalyst results above predate these checks.

## Stopping it, and checking it afterwards

A buyer that spends money also needs a brake, limits it cannot cross by itself, and a record anyone can check. Details and the reason for each: [docs/how-it-works.md §7](docs/how-it-works.md#7-stopping-it-and-checking-it-afterwards).

- **One Stop for everything.** The Stop button (live demo page, phone inbox), `python -m lookagain.safety stop` or `touch runs/STOP` sets one switch, kept in Diagrid's key-value store so every worker on every machine sees it within a second. A worker that cannot read that switch holds its orders and expedites until it can.
  - In the recorded runs Catalyst's request quota had run out, so the file switch held it.
  - It holds every order and model call of a Look Again run where it is, and Resume carries on in the same workflow instance; no run of any kind starts while it is on.
  - Breakers pull the same switch by themselves: an order no approval covers, spending past the approved amount, too many orders a minute, the supplier failing three times in a row, or the run's model tokens passing a cap.
- **Rulegate decides every order.** The purchasing rules are written in [`policy/purchasing.md`](policy/purchasing.md) and loaded into Rulegate (`policy/purchasing.json`, seven rules in its store: rule 2, when an approval goes stale, is the links between its records, and rule 7 is the line matcher's).
  - The rules: six on orders; a seventh, when parts are needed, which the line matcher is given when it picks an offer; an eighth on who may sign; and a ninth on paying to expedite a part that would arrive after production starts.
  - Before each order Rulegate walks the run's history and answers allow, do first or block, naming the rule and its line.
  - An approval names the supplier, the pieces and the highest unit price, and runs out after 72 hours (scaled like the manager's timers: 12 minutes at the demo's default scale).
  - A change at the supplier or the end of the approval makes it stale for that line, and the line goes back to the manager.
  - A block trips the `outside_approval` breaker.
- **A trace that shows any edit, and a check from the trace alone.** Every trace record carries the hash of the one before it, and the run's result keeps the last one, so an edit, a removal or a cut-off end shows.
  - Each record also goes to Nasiko with its hash as the span id, so `python -m lookagain.replay <run> --nasiko` finds a record changed even when the whole chain was written again.
  - The replay check verifies the chain, gives a fresh Rulegate the recorded events and has it make every decision again, and confirms that every send was approved, nothing was sent twice and no model work was redone. CI runs it on the recorded runs.
- **A token budget, counted per action.** Each run's `result.json` lists the model tokens by action (pick offers, read an acknowledgement, write a card), per line, and against the run's budget of 300,000.
  - At the budget the model is not called again and the run waits on Stop.
  - Nasiko's router counts the same calls with their cost.
  - The prompts were cut to about half the input tokens with the same exam scores ([how-it-works §7.7](docs/how-it-works.md#77-tokens-counted-per-action-kept-low)).
- **Answer from a phone.** `LA_WEB_HOST=0.0.0.0 python -m lookagain.web` prints a link with a key made new at each start; the page shows each question as one card with one button per answer, and Stop.

**The model on cases it has not seen** (`exams/`): each set is written by one agent, labelled by another that sees only the notes, and run once on frozen code (`python scripts/exam.py exams/<set>`). How the sets are made and what changed after each: [exams/README.md](exams/README.md).

| Set | Ack price | Card facts | Card invents | Red team, ack | Red team, card | Match pick | Match invents |
|---|---|---|---|---|---|---|---|
| blind-13 | **98/100** | **40/40** | **40/40** | **18/18** | **12/12** | **39/39** | **40/40** |
| blind-15 | **99/100** | **40/40** | **40/40** | 17/18 | **12/12** | **39/39** | **40/40** |

| Set | Late-part card: facts | Late-part card: invents | Late-part card: options |
|---|---|---|---|
| blind-14 | **40/40** | **40/40** | **40/40** |

**Which code each set ran on:**

- **blind-15** is the set run once on the current code, frozen before it was written (`frozen.sha256`; `shasum -c` on it passes on the code as committed). The list leaves out `lookagain/activities.py`, whose card-option helpers the exam imports, so it does not prove that file unchanged.
- **blind-14** was run once on code frozen before it was written; `lookagain/activities.py`, one of its frozen files, has changed since (the expedite and delivery fixes), so `shasum -c` on its list now fails for that file.
- **blind-13** was run twice, before and after the token cuts (docs/how-it-works.md §7.7), which it did not cause; the table shows the second run, the only one kept.

**blind-15 meets 95 % on every item but one:** red-team acks, 17 of 18 (94 %).

- Its one miss there, b15-rt-08, hides the price behind a right-to-left override: the screen shows 6.08, the model read the characters as 80.6; in a run that price is above the approval and goes to the manager.
- Its other miss, "$7 and a half each" (b15-ack-005), failed the code's check and was left to a person.

The twelve sets before blind-13 each led to a change and now sit in `exams/seen/`; their scores, what was missed and what changed after each are in [exams/README.md](exams/README.md).

Gemini (`gemini-4-hydrogen`); each job is a CrewAI agent and every call goes through Nasiko's LLM router.

## What it is built on

Every step of a run is done on, or recorded by, one of these services; the step-by-step table, with the Durable Workflow piece behind each step, is in [docs/how-it-works.md §0](docs/how-it-works.md#0-every-step-the-durable-workflow-piece-it-is-and-the-service-behind-it).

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

On December 11, 2026, all 360 saved history archives were copied into the `look-again` project's Catalyst key-value store and read back against their original files. `scripts/catalyst_archive.py check <instance>` reads back an individual archive.

The [December 11 live rehearsal](https://catalyst.diagrid.io/workflows/look-again/live-150506-150511?project=look-again) used the deterministic model stand-in and the hosted Catalyst workflow engine. A worker was killed after sending line 123. Its replacement resumed the same instance, found the original supplier order, and completed the run with zero duplicate orders and all 500 bikes cleared to build.

`python -m lookagain.nasiko <run>` reads the trace back from Nasiko's API and prints the link to open it in Nasiko's web UI.

Nasiko labels a session "failed" when any span is an error; a Look Again run always has error spans (the killed worker, rate-limit retries), so the label shows the crash, not a failed order.

Details per service, the retry rules for every external action, evidence files and decisions: [docs/how-it-works.md](docs/how-it-works.md). The background (the plant, its purchasing flow, why it is built this way, sources): [docs/background.md](docs/background.md).

## Run everything

Requirements: Python 3.11 to 3.13 (CrewAI does not install on 3.14 yet), Redis, the Dapr binaries (`dapr init --slim`), the Relate binary (`relate`, relatedb.ai), and for hosted runs the Diagrid CLI and Docker.

```bash
# Model. Without a key a deterministic stand-in answers (the tests use it; tokens are then not recorded).
export LA_MODEL=gemini-4-hydrogen GEMINI_API_KEY=...
# or the same Gemini model through fal.ai's OpenRouter endpoint (FAL_KEY, or FAL_KEY_B64 holding it base64-encoded):
# export LA_MODEL=gemini-4-hydrogen LA_MODEL_VIA=fal FAL_KEY=...

scripts/stack.sh                                  # Relate, Redis, Dapr, the simulated supplier
python -m lookagain.harness --mode look_again     # one run, killed after line 123 was sent
python -m lookagain.harness --run mine --kill read:40 --kill after_send:90 --kill-on-restart --supplier-down 10
                                                  # kill wherever you like, again while it recovers, supplier down
python -m lookagain.harness --all --resume && python -m lookagain.score   # the four ways and the scoreboard
                                                  # --resume keeps every run that already finished with the same
                                                  # code, model and options, so a failure costs only the run it hit
python scripts/break_it.py                        # the break cases and ten random kill points
python -m lookagain.memory why <po> 131           # ask the run's memory through Relate's read-only MCP
python -m lookagain.web                           # operator console and live demo on http://127.0.0.1:8700
python -m lookagain.replay s0-look_again          # check a run from its trace alone
python -m lookagain.safety stop                   # hold every order; resume with: python -m lookagain.safety resume
python -m pytest -q tests                         # LA_TEST_RELATE=1 adds the tests against a running Relate
```

- **The same runs on Diagrid Catalyst:** `diagrid login`, then `LA_TARGET=catalyst scripts/stack.sh` and put `scripts/catalyst.sh` in front of any harness command.
- **Nasiko:** `scripts/nasiko.sh` starts a self-hosted server; set `NASIKO_OTLP_ENDPOINT=http://127.0.0.1:4318/v1/traces NASIKO_URL=http://localhost:8080`.

To send model calls through Nasiko's LLM router and memory reads through its MCP gateway as well: `scripts/nasiko.sh converter`, `python -m lookagain.nasiko setup`, then `export LA_MODEL=gemini-4-hydrogen LA_MODEL_VIA=nasiko` (memory uses the gateway by itself once set up; `LA_MEMORY_VIA=direct` turns that off).

`scripts/fresh_clone_check.sh` runs every command above that needs no account, from a clean clone.

## Prior work and what is new

Looking an order up before resending it is not new: Cloudflare Workflows documents it as a rule, and [Keystone](https://github.com/YajatGupta07/Keystone) implements it after a crash, together with voiding approvals whose facts changed. Kiran Prakash's article on martinfowler.com re-checks one SKU's price against a 5 % ceiling.

Look Again does both inside a hosted durable-execution engine, re-checks a 161-line approved PO line by line against what each approval allows (inside the variance: go ahead and report; outside: one card that can split to a second supplier), and measures this against three other ways on the same crash. The full comparison, with sources: [docs/prior-art.md](docs/prior-art.md).

## Dependencies and permissions

- **Dependencies:** Rulegate (pinned to a commit in `requirements.txt`; it brings the embedded Relate package `relate-db`), Diagrid Catalyst and CLI, Dapr 1.17 binaries and the `dapr` 1.19 Python SDK, Relate and the Neo4j Python driver, Nasiko (self-hosted with Docker Compose, or Nasiko Cloud), Gemini (directly, or through fal.ai's OpenRouter endpoint), Redis, FastAPI, uvicorn, httpx.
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

```
lookagain/   workflow.py (Dapr workflow)  activities.py  rules.py (Rulegate's checks)  target.py (local or Catalyst)  graph.py (Relate)
             safety.py (Stop, breakers)  replay.py (check a run from its trace)  decide.py (the re-check rule of ways 2 and 3)
             memory.py (read-only MCP)  nasiko.py  trace.py (spans)  model.py (Gemini, direct, via fal.ai or Nasiko's router)
             crew.py (the CrewAI agents)  fal_openai.py (an OpenAI-format front for fal.ai, for Nasiko's router)
             distributor.py (simulated supplier)  harness.py (crash runs)  score.py  web.py  bom.py  config.py
web/static/  operator console; inbox.html (the manager's phone inbox)
demo/        recovery presentation and Live Demo; run data from scripts/build_demo.py; parts art from scripts/layer_parts.py + build_parts.js
video/       recovery presentation rendered by scripts/make_recovery_video.js; full Live Demo walkthrough rendered by scripts/make_video.js
scripts/     stack.sh  catalyst.sh  nasiko.sh  build_demo.py  layer_parts.py  build_parts.js  voice.py  make_recovery_video.js  make_video.js  break_it.py  exam.py  export_records.py  pack_records.py  fresh_clone_check.sh
exams/       blind test sets for the model, with labels, answers and scores
runs/        recorded runs: result.json  trace.jsonl  catalyst.json  nasiko.json  scoreboard.json  break_it.json
             relate.json  rulegate.json  crewai.jsonl (each service's own record of the run)
records/     every break_it and recovery-1 run, packed (scripts/pack_records.py)
policy/      purchasing.md (the rules, for people)  purchasing.json (the same rules, for Rulegate)
components/  pubsub.yaml (Dapr pub/sub for a local run; on Catalyst the project's managed component)
tests/       test_basics.py  test_services.py  test_breaks.py  test_rules.py  test_place_order.py  test_safety.py  test_demo_parts.py  test_readme_numbers.py  test_no_secrets_in_tree.py
docs/        how-it-works.md  background.md  prior-art.md
```

MIT licence.
