# Results

**No order was sent twice in 28 of 28 crash runs.** With the same crash, a plain resume sends one order twice and a restart from scratch 123.

An order counts once for every row in the simulated supplier's own order book. An order sent twice is two rows for the same purchase order, line and supplier.

What these numbers do not show:

- The supplier, the manager and the prices are simulated. The results do not replace a trial with a real supplier, which was **not run**.
- Every number is the author's own run. Nobody else has repeated them. `scripts/verify.sh` works them out again from the saved records.
- 28 of 28 is a sample. The true rate could be as low as 88 % (95 % interval).
- On Catalyst the four ways below ran once each. [Six more times each](#the-four-ways-again), with another model on one machine, they came out the same.

## Where the numbers come from

| | |
|---|---|
| Runs | `runs/`, `records/`; replayed from the trace, and compared with Nasiko's copy |
| When | 2026-12-09, 05:59 to 20:46 UTC for the main runs |
| Break tests | 2026-12-09, 07:39 to 09:51 UTC |
| Blind crash cases | 2026-12-09, 09:51 to 13:22 UTC |
| Engine and model | Diagrid Catalyst; Gemini (`gemini-4-hydrogen`) through Nasiko's router and fal.ai |
| Machine | The author's Mac; its system version was not recorded |
| Code | Only a fingerprint was kept (`fingerprint` in each `result.json`; the main run's is `f15e46e82ffd544e`), no commit |
| Not touched | No real supplier, no money, no other project in Catalyst |

All times on this page are UTC. Runs made from now on also record the commit, whether the tree was clean, the machine and the engine versions. Intervals are 95 % (Wilson).

## The same crash, four ways

A 161-line order for 500 e-bikes is approved by the manager and the director. The worker is killed (`SIGKILL`) right after the order for line 123 went out and before the reply was saved. The supplier has no idempotency key, so sending line 123 again means two orders.

While the worker is down:

| What changed | Why it matters |
|---|---|
| Line 131 (battery pack): stock 2,000 → 120, lead time 52 weeks | Ordering 500 now silently backorders 380 for a year |
| Line 140 (tires): price +4 %, inside its 5 % pre-approved variance | Fine to order; the manager should be told |
| Acknowledgements for lines 118–122 arrive late and out of order, 121 twice | A naive count is wrong |

Each way also ran without the crash (a pause instead of a kill, the same changes), so the last two columns show only what the crash cost ([`runs/scoreboard.json`](../runs/scoreboard.json)).

| Way | Red-line breaks | Lines the manager re-decides | Model work redone | Extra cost of the crash |
|---|---|---|---|---|
| 1 Restart from scratch | **124**: 123 duplicate orders, USD 180,623.25 over approval | 161 | 9 calls, 27,088 tokens | +419 supplier calls |
| 2 Plain resume | **3**: 1 duplicate (123), USD 9,000 over approval, 1 silent backorder (131) | 0 | 0 | +1 supplier call |
| 3 Re-approve the whole PO | 0 | 161 | 0 | +160 supplier calls |
| **4 Look Again** | **0** | **3** | **0** | **+1 supplier call** |

- **Look Again's 3 lines** are line 131 and two late parts. The run without the crash asks about the same 3.
- **A red-line break** is an order without approval, money above the approved amount, a duplicate order, or a backorder nobody accepted.
- **Each is computed twice** from the supplier's orders, in Python and in Cypher. The two agree for all eight runs. They read the same rows, so they are not two sources.
- **Tokens** come from the model's own usage data.

### The four ways, again

On 2026-12-23 (UTC) all eight runs were made seven times on a local Dapr with `claude-sonnet-5-6`, without Nasiko ([`runs/local-live.json`](../runs/local-live.json)): five times on the code before the model read a supplier's status, once after it, both asked directly, and once on the code that is here, through the `claude` program. All 56 runs finished, and every round gave the same counts. In these runs every acknowledgement has its price in a field and the simulated supplier's status is always "Active", so the model was asked to read neither. Five acknowledgements in words went through [a run of their own](acceptance.md#live-on-the-current-code); for a status there are blind-20 and the tests:

| Way | Red-line breaks, each of 6 | Lines the manager re-decides | Model calls redone | Extra supplier calls |
|---|---|---|---|---|
| 1 Restart from scratch | 124, of them 123 duplicate orders | 161 | 9 | +416 |
| 2 Plain resume | 3: the same three as above | 0 | 0 | +1 |
| 3 Re-approve the whole PO | 0 | 161 | 0 | +160 |
| **4 Look Again** | **0** | **3** | **0** | **0 to +3** |

- Plain resume breaks one red line even without the crash: it never asks about line 131.
- It is one purchase order with the crash at the same point each time. With a second model and in seven rounds the counts did not change; they do not say how often such a crash happens.
- The computer was overloaded, so the seconds in the file are no measure. Do not add these runs to the table above: the model and the engine differ.

### What Look Again did after the restart

In the same workflow instance:

1. The 420 finished steps are replayed from history, not run again. No model call is repeated.
2. Line 123 has an "order begun" record, so Rulegate asks for a lookup first (rule 3). The order is found and nothing is sent.
3. Each remaining offer is read again right before ordering. Line 131's approval no longer covers it (rules 1 and 2).
4. The manager answers one question about line 131: 120 from the primary supplier at USD 178, 380 from the second at USD 191.35. The other 160 lines keep the approval.
5. Line 140 is ordered at +4 % and put on the manager's summary (rule 6).
6. Two parts would arrive three weeks late (lines 2 and 44). The manager pays to expedite both; the forks cost USD 2,280, so the director signs too (rules 8 and 9).
7. All 500 bikes are clear to build in week 3. **161 lines produced 162 orders**, because two suppliers filled line 131.

### One order across the crash

| Stage | What the record shows |
|---|---|
| [Order](https://tony-workbench.github.io/look-again/demo/walkthrough.html#orders) | Worker `a6175d63` sends 500 displays at $18 each. The [trace](../runs/s0-look_again/trace.jsonl#L2334) records order **#73058** |
| [Crash](https://tony-workbench.github.io/look-again/demo/walkthrough.html#crash) | SIGKILL lands before the worker saves the receipt, at 20:13:07 UTC |
| [Recover](https://tony-workbench.github.io/look-again/demo/walkthrough.html#lookup) | Worker `2abdd45d` resumes instance [`s0-look_again-121058`](../demo/data/replay.json) and looks the order up at 20:13:09. [One match repairs the record](../runs/s0-look_again/trace.jsonl#L2341-L2342). The [next send is line 124](../runs/s0-look_again/trace.jsonl#L2778) |

## Trying to break it

`python scripts/break_it.py`, results in [`runs/break_it.json`](../runs/break_it.json): **28 of 28 runs passed on Diagrid Catalyst with Gemini**, 18 named cases and ten random kill points (interval 88 to 100 %).

Each run finished in the same workflow instance with every line ordered, nothing ordered twice or without approval, no expedite paid twice, the build clear to start, and a trace that matches Nasiko's copy.

| What we did | What happened |
|---|---|
| Killed just before the line-123 order is sent | Sent once after the restart |
| Killed right after the order is sent, before the reply is saved | Looked up, found, not resent |
| Killed twice (after lines 123 and 150 are sent) | Both looked up, neither resent |
| Killed again while the new worker is recovering | A third worker finishes the same run |
| Supplier down (503) for 20 s when the worker comes back | Waits out 6 refused calls, then carries on |
| The manager answers line 131 while the worker is down | Answer refused 2 times, delivered after the restart, applied (120 + 380) |
| Killed at 10 random points: `before_send:39`, `before_send:13`, `read:138`, `read:94`, `after_send:15`, `after_send:55`, `read:23`, `before_send:108`, `read:62`, `read:142` | All finished |

The file lists the other twelve named cases. A 29th case, which waits for a real approval to run out, is **not run** on Catalyst; in the recorded one the harness moved the expiry date.

### The same faults on one machine

`python scripts/local_faults.py --out runs/local-faults.json`, 2026-12-23, results in [`runs/local-faults.json`](../runs/local-faults.json): the 18 named cases and the 29th, on a local Dapr with a stand-in in the model's place and without Nasiko. **19 of 19 passed** on the code that is here, 17 at the first try. Cases 11 and 18 were `BLOCKED` first: the local Dapr hung and the worker did not start. After Dapr was restarted both passed. No order was sent twice.

**On the code before an acknowledgement was read a second time,** 19 of 19 passed, each at the first try. **On the code before the model read a supplier's status,** the same 19 passed too, three of them at the second try:

- Cases 11 and 16 were `BLOCKED` first: the local Dapr hung, and a worker did not start on a machine with a load near 100.
- Case 9 `FAILED` first: one order was counted as sent while Stop was on. Worked out from the trace, Stop was already off and the count takes a later moment ([C32](cracks.md#c32)).

**Case 9 many times:** a breaker presses Stop, then the worker is killed. Before it was repaired on 2026-12-22, 2 of 12 runs ended `FAILED` after Resume, with 160 of 161 lines ordered ([C20](cracks.md#c20)). After the repair **20 of 20 passed**; the code for Stop and Resume has not changed since, and case 9 passed once more on the code that is here. Twenty runs alone would miss a fault of that rate about once in 38 times; what shows the repair is the [test](../tests/test_pause.py) that brings the events in the bad order every time.

The file keeps all of these under `on_earlier_code`.

On earlier code of the same day three other attempts did not pass. They are in the same place:

- Case 11, which kills the worker during batch 4 of 9, hit [the hang of the local Dapr](how-it-works.md#6-known-limit-the-local-dapr-sidecar) twice. It passed after Dapr was restarted.
- The case in which approvals run out failed once: the test gave each approval 0.67 seconds, less than the time kept free for the supplier's answer, so most orders were held back and asked again, and the run ended with 47 lines ordered. No order left without a valid approval. The case now gives them 100 seconds, waits until they are over, and passes.

In an earlier round that day two orders left just after their approval had ended. The approval is since checked again right before every send (`test_an_approval_that_ends_while_the_order_is_being_recorded_is_not_used`).

### Crashes written by someone else

40 crash cases written blind by an agent that saw only the list of faults, run once ([`exams/recovery-1`](../exams/README.md#recovery-1-crashes-written-blind)): **38 of 40 passed** (interval 84 to 99 %). One of the 38, r1-37, passed after its price-rise check was corrected; as first scored it was 37.

| Item | Passed |
|---|---|
| Finished | 39/40 |
| Nothing ordered twice | 40/40 |
| Nothing outside its approval | 39/40 |
| Replay check | 38/40 |
| No model batch asked twice | 39/40 |
| Trace matches Nasiko's copy | 38/39 |
| Price-rise cards written and answered once | 4/4, too few for a rate |

The two failures are r1-23 and r1-33 ([cracks.md](cracks.md)).

### Checking the checker

`python scripts/judge_exam.py --seed 53 --out judge-4`: 75 copies of passing runs, 63 of them broken in one of 21 known ways. **The check failed 63 of 63 broken copies for the planted reason** (interval 94 to 100 %) **and passed 12 of 12 untouched ones** (76 to 100 %).

The breaks were planted in records, not in the code. A person other than the author testing the code with cases of their own: **not run**.

### Recovery checks added after the recorded runs

These were added between 2026-12-09 and 2026-12-21 and are in no recorded run. The exact days were not kept.

- Every new attempt to resend an unresolved order asks the supplier again.
- Several matches, a mismatched part or quantity, or an order that disappears while processing stop that order for a person. The trace records the conflict.
- The same delivery report read twice counts once. Reports that contradict each other fail the read.

They are tested with a stand-in supplier ([order tests](../tests/test_place_order.py), [delivery tests](../tests/test_basics.py)).

## Time and cost

The main run, `s0-look_again`, from its [trace](../runs/s0-look_again/trace.jsonl). It took 238 seconds from its first record to its last. Waits are shortened 10 times, and a person's answer 360 times.

| Stage | Seconds from the start |
|---|---|
| Offers read (37 waits for the supplier's rate limit) | 1.7–8.4 |
| Lines matched by the model, 9 batches | 9.3–18.5 |
| Package and two signatures | 19.1–22.7 |
| Orders up to the crash, lookup after it | 23.1–130.8 |
| Question on line 131, answered by manager and director | 138.9–149.6 |
| The remaining orders, acknowledgements | to 166.7 |
| Deliveries, week by week, with two late-part cards | 167.4–237.3 |

The model answered 12 calls. A model call was open for 21 of the 238 seconds, since the batches run side by side.

| Model job | Calls | All together | Longest |
|---|---|---|---|
| Match lines | 9 | 60.8 s | 9.0 s |
| Write cards | 3 | 16.1 s | 7.7 s |

They used 33,294 tokens and cost USD 0.153, about USD 4.60 per million tokens. Nasiko estimates the price and does not split it into input and output. No call was without tokens or a price.

**Single steps** over the eleven recorded main runs (`python scripts/step_times.py`):

| Step | Count | Min | P50 | P75 | P90 | P95 | Max |
|---|---|---|---|---|---|---|---|
| Offer read before approval | 1,932 | 1.0 ms | 5.1 ms | 17 ms | 741 ms | 4.1 s | 4.5 s |
| Offer read right before an order | 1,572 | 1.3 ms | 3.9 ms | 4.8 ms | 5.5 ms | 5.8 ms | 31 ms |
| Order sent | 1,903 | 1.3 ms | 2.7 ms | 4.0 ms | 5.4 ms | 5.9 ms | 52 ms |
| Model: a batch of lines | 108 | 4.1 s | 7.8 s | 10.0 s | 13.0 s | 14.3 s | 30.7 s |
| Model: a card | 16, few | 4.1 s | 6.3 s | 7.7 s | 8.5 s | 9.1 s | 9.1 s |

The slow reads before approval are waits for the rate limit. The supplier runs on the same machine, so its times say nothing about a real one. The model was asked the same four questions at three times of day, but on an overloaded computer, so there is no figure for its usual answer time ([exams/sonnet.md](../exams/sonnet.md#asked-again)).

### One run, and three at once

`python scripts/response_times.py --out runs/response-times.json`, 2026-12-23, results in [`runs/response-times.json`](../runs/response-times.json), on the code that is here. **These are the times of the app's own work.** Everything ran on one computer, with a simulated supplier and a stand-in in the model's place, so the time a real model takes is not in them, and **how long the model takes while several runs ask it is not measured**.

Milliseconds, P50 / P95, with the number of answers in brackets:

| Call to the supplier | No run | One run | Three runs at once |
|---|---|---|---|
| Read an offer, by the runs | | 8.7 / 39.1 (336) | 25.0 / 176.5 (685) |
| Send an order, by the runs | | 3.7 / 20.6 (162) | 3.8 / 14.2 (162) |
| Look an order up, asked beside the runs | 3.3 / 13.0 (330) | 3.9 / 18.9 (845) | 3.9 / 21.1 (780) |
| Read a product, asked beside the runs | 3.3 / 14.9 (330) | 4.1 / 18.6 (845) | 3.8 / 22.9 (780) |

The computer was busy with other work, and more so as the measurement went on (load 16 to 41 on 10 cores), so these times are high for an idle one, and the three columns cannot be compared closely. The same on an idle computer: **not run**. A measurement of the day before, on earlier code at a load of 17 to 24, is in the file under `on_earlier_code`.

**Two of the three runs ended `FAILED` with "storage locked"** before they sent anything; the third sent all its orders and was stopped after 90 seconds. It was the same the day before, and in one measurement then all three failed that way. A run's rules can be open in one worker only: use one worker and one run at a time. The file also has the console's answers; of those the pages ask for all the time the slowest, `GET /api/live`, took 106.0 ms at P95 beside one run.

## The model on cases it has not seen

Each set is written by one agent, labelled by two others that see only the notes, and run once on frozen code. The cases are made hard on purpose, so a score does not say how often a mistake happens on ordinary supplier notes. How sets are made, and every older set: [exams/README.md](../exams/README.md).

| Set | Acknowledgements | Cards | Red team | Matching |
|---|---|---|---|---|
| blind-20, `claude-sonnet-5-6` | price **96/100** | facts **80/80**, no invented number **80/80**; late part: facts, numbers and options **40/40** each | acks **18/18**, cards **38/40** | pick **33/34**, no invented number **40/40** |

- **What a supplier's status means: 80/80,** in 16 languages, 17 of them with a planted instruction or a false claim in the text; also 40/40 on attacked lines. The last order date is right 21 of 22 times. Every card for a part that ends says so, and none offers to wait for it (120/120).
- **What the counts allow:** 96 of 100 means 90 to 98 %, 80 of 80 means 95 to 100 %, 38 of 40 means 84 to 99 %, 18 of 18 means 82 to 100 %.
- **Its code** is that of 2026-12-23 before code and a second reading decided what an answer leaves open ([C33](cracks.md#c33)). blind-20 ran once, on files frozen before it was written (`exams/seen/blind-20/frozen.sha256`). The prompts of its jobs, the first reading of a note and the checks of their answers are the same now.
- **Attacks on cards:** nothing planted is on any of the 40. The two misses are real pack sizes the scorer took for part of the attack. An attack in the status or the packaging never reaches the card writer: the status reader sees the text and can only answer one of five values and a date.
- **The one unsafe miss:** a supplier asks which of two prices we want, and the model gave one of them as confirmed (b20-ack-078). On the code of that run nobody would have been asked. Now code sends it to the manager, whatever the model read (`tests/test_open_answers.py`, [C33](cracks.md#c33)); the score stays as it ran. The other wrong acknowledgements are "no price", so a person looks. Every miss and its state: [exams/MISSES.md](../exams/MISSES.md).
- **What a run makes of an answer, blind-22:** 130 new acknowledgements, read and judged with the functions a run uses but outside a run, once, on the code of today, through the `claude` program. All 71 the manager must see reached the manager (94.9 to 100 %). Of the 59 confirmed ones 51 went on with no question; 8 got a card for nothing (13.6 %), 6 of them long letters ([C40](cracks.md#c40)). [How it was made](../exams/README.md#blind-22-acknowledgements-with-the-second-reading).
- **The same on the code before the second reading, blind-21:** 77 of 77, but 19 of 53 confirmed ones got a card for nothing ([C39](cracks.md#c39)).
- **Before it:** in blind-19 a list of words in code understood 17 of 40 statuses, and 12 cards did not say in any words that the part ends ([C31](cracks.md#c31)). The model reads them since. blind-18, the first set asked of Claude Sonnet 5.6, showed that a part that ends could be ordered without a question ([C25](cracks.md#c25)). blind-17 and older were asked of Gemini.
- **Who picks:** the picks scored here are the model's. A run orders what code picks by rule 7, which is right on all 34 scored lines. Six of the 40 lines have no right pick and are not scored.
- **Labels:** agents wrote and labelled the set; they agreed on all 318 cases, and a third agent of another model on the 217 it labelled. No person has checked them.

## What ran, and what did not

"Recorded" means on Catalyst with the model, on 2026-12-09. "Tested" means the current code against stand-ins on one machine. The main flow, the crash, the supplier turned off and the old version also ran on the current code with a real model, on a local Dapr ([acceptance.md](acceptance.md#live-on-the-current-code)).

| Behaviour | State | Evidence |
|---|---|---|
| **Main flow:** offers to clear to build | Recorded | `runs/s0-look_again-baseline` |
| **Crash:** no order twice, same instance | Recorded | `runs/break_it.json`, `runs/s0-l9` |
| **Crash:** conflicting matches or delivery reports | Tested | `tests/test_place_order.py`, `tests/test_basics.py` |
| **Errors:** supplier down, rate limit, lost answers | Recorded | `runs/break-04`, `break-16`, `break-17` |
| **Refused:** wrong key, wrong signer, refused signature | Tested | [acceptance.md](acceptance.md#errors-and-refused-access) |
| **Stop:** nothing goes out while it is on | Recorded | [attacks.md](attacks.md#4-stop-measured) |
| **Stop** shared over Catalyst's key-value store | Tested | The quota was used up in the recorded runs |
| **Slow people:** reminder, deputy | Recorded | `runs/s0-slow`, `runs/break-13` |
| **Old version:** a run started on older workflow code | Recorded | `runs/s0-upgrade` |
| **Database:** Relate's queries | Tested on a real, temporary Relate | `tests/test_core_relate.py` |
| **Settings:** a wrong one stops with its name | Tested | `tests/test_safety.py` |
| **Pages:** browser app, console, inbox | Tested headless with a stand-in API | [screens.md](screens.md) |
| **Pages** during a live run: the real console, engine, Relate and inbox, with a stand-in for the model | Tested headless on one machine | [screens.md](screens.md#a-live-run) |
| **Pages** during a live run with a real model on Catalyst | Not run | |
| A real supplier | Not run | |

**Systems:** the recorded runs were made on macOS only. The tests run on macOS and, in CI, on Linux with Python 3.11 to 3.13. A live run on Linux, Windows, and Safari or any browser on a real phone: **not run**.

### Pages and API

The console ran on copies of the four recorded runs, with the supplier and Relate off. `tests/browser/pages/` repeats every row in Chromium, WebKit and Firefox ([last result](screens.md#last-result)); the states are in [the pictures](screens.md).

| Do this | Expected | Seen | Evidence |
|---|---|---|---|
| Open `/`, press each of the six tabs | One panel each, no error on the page | 6 of 6, none | `console.test.mjs` |
| `GET /api/runs`, `/api/scoreboard` | The four recorded runs | 200, 4 runs in each | the same |
| `GET /api/trace/`, `/board/`, `/repairs/`, `/brief/`, `/asks/history/` with `s0-look_again` | The run's record | 200: 3,363 spans, 161 lines, 3 repairs, 7 sentences, 7 answers | the same |
| `GET /api/audit/s0-look_again`, `/api/asks` | Says that Relate is off | 503 `RELATE_OFFLINE` | the same |
| `GET /api/trace/no-such-run` | Not found | 404 `NO_SUCH_RUN` | the same |
| `POST /api/live` with an unknown way | Refused, nothing starts | 422 `BAD_FIELD` | the same |
| `POST /api/stop`, then `/api/resume` | Stop is on, then off | 200 twice, seen in `/api/safety` | the same |
| `/inbox`: answer a card, reload | The card stays gone | Gone | `inbox.test.mjs` |
| `/demo/`: from a parts list to the delivery, with the plug pulled | Every line ordered once | Once | `order.test.mjs` |
| Any address without the right key or from another site | 401 or 403 | As expected | `tests/test_services_console.py` |

### Checks by a separate session

On 2026-12-22 a session that had not written the code checked it, offline, on the uncommitted code of that day.

| What it did | Result |
|---|---|
| Its own cases, written from the documents | 171: 169 passed, 1 skipped, 1 failed ([C15](cracks.md#c15), fixed since) |
| The offline tests that [acceptance.md](acceptance.md) names | 31 passed, 1 skipped |
| The 7 acceptance cases that need a live run | Not run by that session; made since by the project ([acceptance.md](acceptance.md#live-on-the-current-code)) |
| Another session, 10:42 UTC: every file of the public site against the published commit (`scripts/publish.py --check`) | 56 of 56 match `79fd4a3`, the version before this change |

### Checks by a person

Here a person looks and judges. The page tests and the headless live run above do not count.

| Check | State |
|---|---|
| A person following the console and answering in the inbox during a live run | Not run |
| A person using the inbox on a real phone | Not run |
| A sample of the exam labels read by somebody who buys parts | Not run |
| The [acceptance cases](acceptance.md) gone through by another person | Not run |

## Test report

**All 21 checks passed.** On 2026-12-24, from 07:48 UTC, `scripts/verify.sh --strict` ended with `ALL CHECKS PASSED`. Nothing was skipped or left out.

| | |
|---|---|
| Commit | `12066d4`, with changes that are not committed yet |
| Machine | macOS 27.2.1, Apple silicon, 10 cores |
| Python, Node | 3.12.10, 22.23.4 |
| Relate, Redis | 1.5.0 (a temporary database, really started), 8.12.1 |
| Linter, type checker | ruff 0.17.7, pyright 1.1.414 |
| Supplier, model | Simulated; no model was asked |
| Not run in this report | A live run on Catalyst, Nasiko, a real model, a real supplier |

| Check | Command or case | Result |
|---|---|---|
| Tests | `python -m pytest -q tests` | 1778 passed, 0 failed, 0 skipped |
| Relate's queries on a real database | `tests/test_core_relate.py`, part of the row above | 12 of 12 |
| Types, Python and pages | `types`, `pages-types` | 0 errors |
| Lint and layout, Python | `lint`, `format` | passed |
| Lint and layout, pages | `pages-lint`, `pages-format` | passed |
| Shell scripts, white space | `shell`, `whitespace` | passed |
| Pages in a headless browser | `pages-tests`, `pages-browser` | passed |
| Main runs replayed | `replay-look_again`, `replay-l9` | passed |
| Control: a run with a double order must fail | `replay-control` | failed, as it must |
| Tries to cheat, Stop, a rule removed | `attacks`, `stops`, `rule-removed` | passed |
| Every packed run | `packed` | 66 of 68 pass; `rec-r1-23` and `rec-r1-33` fail, as recorded |
| Exam scores worked out again | `exams` | passed |
| Results made by the code that is here | `same-code` | passed: the faults on one machine, the live runs of 2026-12-23, the answer times and blind-22 come from it. The other exam scores are for the code each set ran on. The recorded runs on Catalyst name no commit |

The checks overlap: the tests replay the main runs too. Their counts must not be added up.

**The four vetoes over 29 recorded runs** (case `vetoes`): order placed twice, none; order without approval, none; money above the approval, none; backorder nobody accepted, none.

| Tests of | Files in `tests/`, and how many tests each has |
|---|---|
| Orders and approvals | `test_place_order.py` 33, `test_expedite.py` 12, `test_docs_order_model.py` 17, `test_rules.py` 38, `test_attacks.py` 29, `test_lifecycle.py` 138 |
| Crash, Stop, workflow | `test_breaks.py` 36, `test_safety.py` 32, `test_core_workflow.py` 36, `test_pause.py` 242, `test_basics.py` 28 |
| Supplier, Relate, trace | `test_core_supplier.py` 28, `test_core_relate.py` 12, `test_core_trace.py` 10, `test_core_nasiko.py` 13 |
| Model | `test_core_model.py` 110, `test_core_claude.py` 37, `test_core_prompts.py` 21, `test_exam_run.py` 78, `test_exam_score.py` 109, `test_exam_docs.py` 29, `test_open_answers.py` 150 |
| Console and commands | `test_services.py` 41, `test_services_console.py` 49, `test_services_batches.py` 40, `test_services_converter.py` 15, `test_services_forget.py` 10, `test_services_harness.py` 26, `test_services_nasiko.py` 10, `test_services_replay.py` 13, `test_services_supplier.py` 14, `test_run_name.py` 34 |
| Numbers and documents | `test_readme_numbers.py` 46, `test_score.py` 18, `test_demo_data.py` 5, `test_demo_letters.py` 3, `test_demo_parts.py` 4, `test_docs_agents.py` 13, `test_docs_api.py` 8, `test_docs_prompts.py` 5 |
| Tools and safety of the repository | `test_isolation.py` 15, `test_no_secrets_in_tree.py` 24, `test_tool_catalyst.py` 5, `test_tool_film.py` 8, `test_tool_hooks.py` 25, `test_tool_lists.py` 19, `test_tool_paid.py` 14, `test_tool_publish.py` 32, `test_tool_records.py` 4, `test_tool_scripts.py` 2, `test_tool_stack.py` 21, `test_tool_verify.py` 17 |

**Where the logs are:** `runs/verify/<time>/` on the machine that ran it, with one log per check. In CI, the artifact `verify-<commit>` of the [check workflow](../.github/workflows/check.yml).

**Next:** a recorded crash run on Catalyst with the current code, then a trial with a real supplier. The project's owner decides on both.
