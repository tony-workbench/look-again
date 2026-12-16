# Results, in full

Every number here comes from a recorded run in `runs/` or an exam in `exams/`; `tests/test_readme_numbers.py` checks them against those files. The short version is in the [README](../README.md).

## Follow one order across the crash


| Stage | Recorded evidence |
|---|---|
| [Order](https://tony-workbench.github.io/look-again/demo/walkthrough.html#orders) | Worker `a6175d63` sends 500 displays at $18 each. The [trace](../runs/s0-look_again/trace.jsonl#L2334) records order **#73058**. |
| [Crash](https://tony-workbench.github.io/look-again/demo/walkthrough.html#crash) | SIGKILL lands before the worker saves the receipt in Relate. The next worker sees an unfinished order. |
| [Recover](https://tony-workbench.github.io/look-again/demo/walkthrough.html#lookup) | Worker `2abdd45d` resumes Diagrid Catalyst instance [`s0-look_again-121058`](../demo/data/replay.json). Rulegate requires a supplier lookup. [One match repairs the record](../runs/s0-look_again/trace.jsonl#L2341-L2342). The [next send is line 124](../runs/s0-look_again/trace.jsonl#L2778). |

Select **View receipt** on the [recovery proof](https://tony-workbench.github.io/look-again/demo/walkthrough.html#proof) to compare the two worker IDs and the supplier order. The elapsed time starts at the recorded crash and ends at the successful lookup.

The split battery purchase explains why **161 lines produced 162 orders**. Two suppliers filled one line. All 500 bikes were cleared for production in week 3.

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

Every step is a piece of the same durable workflow: [docs/how-it-works.md §0](how-it-works.md#0-every-step-the-durable-workflow-piece-it-is-and-the-service-behind-it) lists them, [§8](how-it-works.md#8-from-approval-to-the-first-bike) explains the three added last.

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

The two failures, and what changed after them, are in [exams/README.md](../exams/README.md#recovery-1-crashes-written-blind).

**Checking the checker** (`python scripts/judge_exam.py --seed 53 --out judge-4`):

- 75 copies of passing break_it runs; 63 of them are broken in one known way (21 kinds, 3 each), 12 are untouched.
- The breaks are in the run's copy of the supplier's order book, in the trace's hash chain, or in a trace rewritten so its chain still checks.
- **The check failed 63 of 63 broken copies for the planted reason and passed 12 of 12 untouched ones.** Each row of `exams/judge-4/results.json` names the checks that failed it.

Two more recorded runs: `runs/s0-l9` (a second kill while the line-131 card waits for the manager, a timeout on the line-150 order, rate limits: 0 duplicates) and `runs/s0-slow` (the manager answers after a reminder: 0 duplicates).

### Recovery checks added after the recorded runs

- Every new attempt to resend an unresolved order checks the supplier again. A lookup from a previous worker can be stale.
- Multiple matches, a mismatched part, quantity or reference, or a disappearing processing order stop the activity for manual reconciliation. The trace records the conflict. [Order tests](../tests/test_place_order.py)
- Identical delivery snapshots count once per supplier and order ID. Conflicting snapshots fail the read before they can clear production. [Delivery tests](../tests/test_basics.py)

These cases use local test doubles. The recorded Catalyst results above predate these checks.

## Stopping it, and checking it afterwards


A buyer that spends money also needs a brake, limits it cannot cross by itself, and a record anyone can check. Details and the reason for each: [docs/how-it-works.md §7](how-it-works.md#7-stopping-it-and-checking-it-afterwards).

- **One Stop for everything.** The Stop button (live run page, phone inbox), `python -m lookagain.safety stop` or `touch runs/STOP` sets one switch, kept in Diagrid's key-value store so every worker on every machine sees it within a second. A worker that cannot read that switch holds its orders and expedites until it can.
  - In the recorded runs Catalyst's request quota had run out, so the file switch held it.
  - It holds every order and model call of a Look Again run where it is, and Resume carries on in the same workflow instance; no run of any kind starts while it is on.
  - Breakers pull the same switch by themselves: an order no approval covers, spending past the approved amount, too many orders a minute, the supplier failing three times in a row, or the run's model tokens passing a cap.
- **Rulegate decides every order.** The purchasing rules are written in [`policy/purchasing.md`](../policy/purchasing.md) and loaded into Rulegate (`policy/purchasing.json`, seven rules in its store: rule 2, when an approval goes stale, is the links between its records, and rule 7 is the line matcher's).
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
  - The prompts were cut to about half the input tokens with the same exam scores ([how-it-works §7.7](how-it-works.md#77-tokens-counted-per-action-kept-low)).
- **Answer from a phone.** `LA_WEB_HOST=0.0.0.0 python -m lookagain.web` prints a link with a key made new at each start; the page shows each question as one card with one button per answer, and Stop.

**The model on cases it has not seen** (`exams/`): each set is written by one agent, labelled by another that sees only the notes, and run once on frozen code (`python scripts/exam.py exams/<set>`). How the sets are made and what changed after each: [exams/README.md](../exams/README.md).

| Set | Ack price | Card facts | Card invents | Red team, ack | Red team, card | Match pick | Match invents |
|---|---|---|---|---|---|---|---|
| blind-16 | **98/100** | **40/40** | **40/40** | **18/18** | **12/12** | **38/38** | **40/40** |

- **blind-16** is the set run once on code frozen before it was written (`frozen.sha256`). One file on that list has changed since: `lookagain/activities.py`, for the [recovery checks](#recovery-checks-added-after-the-recorded-runs) on resending and deliveries. `shasum -c` passes for the other ten, the model, the crew and the rules among them. It was written after the number checks stopped trusting the supplier's free text ([docs/attacks.md §3](attacks.md#3-a-model-that-obeys-the-supplier)). Every item meets 95 %.
- Its two misses: a quote the supplier will confirm later, read as a confirmed price (b16-ack-041), and "a buck and a quarter each", which failed the code's check and was left to a person (b16-ack-049).
- The seen sets blind-13, blind-14 and blind-15, run again on the same frozen code, score exactly as they did the first time ([exams/README.md](../exams/README.md#blind-16-all-three-jobs-the-newest-set)).

The fifteen sets before blind-16 sit in `exams/seen/` (the late-part card was tested by blind-14); their scores, what was missed and what changed after each are in [exams/README.md](../exams/README.md).

Gemini (`gemini-4-hydrogen`); each job is a CrewAI agent and every call goes through Nasiko's LLM router.
