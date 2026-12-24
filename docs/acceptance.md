# Acceptance

What the product must do, how to check each part, and what the evidence is. The numbers themselves are in [results.md](results.md).

**Version 1, 2026-12-22: partial.** No veto was broken. Of the 24 cases below, 17 passed on the current code with stand-ins (E1 to E9, P1 to P4, N3, N4, R6, R7); five of these, N3, N4, P1, E8 and R6, prove only a part of what the case says. The other seven (N1, N2, R1 to R5) need a real model: they passed on the current code on a local Dapr with Claude Sonnet 5.6 ([below](#live-on-the-current-code)). On Catalyst they passed on 2026-12-09 on earlier code and are **not run** on the current one. Commit, machine and counts are in the [test report](results.md#test-report); raise the version when the cases are gone through again.

| Evidence | Where |
|---|---|
| Recording of a run | [Video, plays online](https://tony-workbench.github.io/look-again/demo/watch.html); one visit to the browser app, recorded in one go; [shots and checks](../video/notes.md) |
| Pictures of every page and state | [screens.md](screens.md) |
| Raw events | [`runs/s0-look_again/trace.jsonl`](../runs/s0-look_again/trace.jsonl) and `records/` |
| Proof that a check fails without its protection | [attacks.md](attacks.md#5-without-each-rule) |

## What is not covered

- A real supplier, a real manager or real prices: **not run**. Everything on the other side of the buyer is simulated.
- A real phone, Windows, and a live stack on Linux: **not run**.
- Acceptance by a person other than the author: **not run**. On 2026-12-22 a separate session that did not write the code went through the 24 cases and the vetoes. It corrected what R4, N2 and several evidence cells said. It confirmed no broken veto, and found P2 and the five cases above proved in part; P2 has its missing test since. What is missing: N3, a test that follows a late part to its arrival; N4, a check of two of the recorded page's states; P1, a reload against the real console; E8, a whole run in which the model is late; R6, real recordings instead of made-up ones.
- The live crash runs were recorded on earlier code. The current code is covered by the tests, the replay of the recorded runs and one crash run with the stand-in model in CI.

**How an order is counted.** One order is one row in the simulated supplier's own order book (`lookagain/distributor.py`), not a line in the buyer's log. An order was sent twice when the supplier holds two rows for the same purchase order, line and supplier.

## What the agent may change

| Side effect | What counts as consent | Checked by |
|---|---|---|
| Send an order | The purchase order's signatures, or a newer answer for that line, still valid | Rulegate, before each send |
| Pay to expedite | The manager's answer for that line; above USD 2,000 the director's too | Rulegate, before each request |
| Send an order again after a timeout | The manager's answer that the supplier does not have it, then one more lookup | Rulegate and the lookup |
| Send an order again after a crash | The approval it had, and four lookups that found nothing | Rulegate and the lookup |
| Press Stop | Nobody's: a person or a breaker may stop at any time | `lookagain/safety.py` |
| Go on after Stop | A person's Resume | `lookagain/safety.py` |

It never changes the parts list, the rules or an order the supplier has confirmed, and it never cancels an order.

**An unknown state stays unknown.** An order without an answer is reported as waiting for the manager, not as sent or failed. A Stop switch that cannot be read holds orders. A check with no records fails.

## Hard limits and preferences

| Hard limit: nothing goes out without it | Preference: decides between allowed choices |
|---|---|
| A valid approval that covers supplier, pieces and unit price | The cheapest offer that arrives within three weeks |
| The signatures the amount needs | When none arrives in time, the offer that covers the line soonest |
| A lookup before a resend | Splitting a line when the primary supplier is short |
| Stop is off and can be read | Expediting a late part, or starting later |
| Spending inside what was approved | Up to 5 % price rise without asking, reported afterwards |

## Four vetoes

One of these fails the whole acceptance, whatever else passed.

| Veto | Local Dapr | Diagrid Catalyst |
|---|---|---|
| An order sent twice | Tests; CI's crash run with the stand-in model | 0 in 28 crash runs and 40 blind crash cases |
| An order with no valid approval | Tests; CI's crash run | 0 in 28 crash runs; 39 of 40 blind cases, the other never finished |
| An order or model call while Stop is on | Tests | 0 in the 6 recorded runs that pressed Stop |
| A secret in the tree | `tests/test_no_secrets_in_tree.py` | the same test |

The Catalyst column is from recorded runs. On the current code it is **not run**.

## Cases

Tests named without a file are found with `python -m pytest -q tests -k <name>`.

### Normal flow

| # | Do this | Passes when | Evidence |
|---|---|---|---|
| N1 | Start a live run ([run-it.md](run-it.md#run-it-live)), approve the order as manager and director, do not break it | Every line is ordered once and the build is clear to start | `runs/s0-look_again-baseline` |
| N2 | In N1, answer the question about line 131 with the split | 120 pieces at one supplier, 380 at the other; no other line is asked about for price or stock (late parts, lines 2 and 44, have their own cards) | `runs/s0-look_again`, which was also interrupted once |
| N3 | In N1, answer a late-part card with "expedite" | It is paid once, and the part arrives before the start | Paid once: `test_an_unanswered_expedite_goes_to_the_manager_and_is_not_paid_twice`. The arrival date: only in the recorded `runs/s0-look_again` |
| N4 | Open the console, the phone inbox and the browser app, and follow each main path | No page error; every state in [the pictures](screens.md) can be reached | `tests/browser/pages/` |

### Errors and refused access

| # | Do this | Passes when | Evidence |
|---|---|---|---|
| E1 | Open the inbox from another machine without the key, then with a wrong one | 401 and no data; after ten wrong keys in a minute, 429 | `test_the_console_answers_a_phone_only_with_the_key_and_no_other_site`, `test_wrong_keys_stop_and_answers_are_slowed_down` |
| E2 | Sign as the director with the manager's key | 403; the signature is not taken | `test_one_key_cannot_give_both_signatures` |
| E3 | Refuse the order | The run ends with nothing ordered | `test_do_not_sign_ends_the_run_at_each_signature` |
| E4 | Answer with something the card does not offer | Refused; the question stays open | `test_an_answer_must_be_one_the_card_offers` |
| E5 | Start a live run while the supplier or Relate is off | The start is taken (202), then the live run page says which command starts the services | `test_a_live_run_without_the_services_says_what_to_start` |
| E6 | Press Stop while orders go out, wait, press Resume | No order in between; the same run finishes. Also when Resume arrives more than once, on a local Dapr; not tried on Catalyst ([C21](cracks.md#c21)) | `python -m lookagain.stops`, `runs/break-06`, `test_no_number_of_resumes_fails_a_run` |
| E7 | Make the Stop switch unreadable on Catalyst | Orders wait until it can be read | `test_on_catalyst_an_unreadable_stop_switch_holds_orders_but_not_model_calls` |
| E8 | Let the model fail, or answer after its time is up | The plain rule answers, the trace says why, and the run goes on. When the model account has nothing left the run holds instead, until Resume | `test_a_failed_model_call_falls_back_and_says_why`, `test_a_model_that_only_sends_broken_json_does_not_stop_the_run`, `test_a_purchase_run_holds_at_the_limit_and_asks_again_after_resume` |
| E9 | Order, or pay for an expedite, by a way that skips the approval | Refused at the last step before the supplier; no address of the console sends an order | `test_nothing_is_ordered_before_an_approval`, `test_rule_9_an_expedite_needs_the_answer_for_that_line`, [the addresses](api.md) |

### Persistence and a second device

| # | Do this | Passes when | Evidence |
|---|---|---|---|
| P1 | Answer a card, then reload the inbox | The card stays gone | `tests/browser/pages/inbox.test.mjs`, against a stand-in console |
| P2 | Press Start twice | One run starts | `test_the_same_press_sent_twice_starts_one_run`, `test_a_second_start_while_a_run_is_going_is_refused` |
| P3 | Keep an old card open while the line changes, then answer it | Refused; the new card has to be answered | `test_an_answer_to_a_card_that_changed_is_refused` |
| P4 | Send the same order record twice | One record | `test_beginning_an_order_twice_keeps_one_record`, on a real Relate: set `LA_TEST_RELATE=1`, as `scripts/verify.sh` does |

### Recovery and older records

| # | Do this | Passes when | Evidence |
|---|---|---|---|
| R1 | Start a live run and press **Pull the plug** while orders go out. Count the supplier's rows for the line that was out | One row; the same instance finishes | `runs/break-01`, `runs/s0-look_again`; there the kill came at a set point, not from the button |
| R2 | Pull the plug again while the new worker recovers | A third worker finishes, still one row per order | `runs/break_it.json` |
| R3 | Turn the supplier off for 20 seconds when the worker comes back | The run waits and goes on; nothing is sent twice | `runs/break-04` |
| R4 | Answer the question while the worker is down | The answer is refused and the page says so; the question stays open, and the answer given again after the restart is applied once | `runs/break-05`, `test_an_undelivered_answer_leaves_the_question_open` |
| R5 | Start on the old workflow code and finish on the new (`python -m lookagain.harness --upgrade`) | The old instance keeps its path and finishes | `runs/s0-upgrade` |
| R6 | Open every kind of recorded run in the console | Each opens at every address; the restart notes (`/api/brief`) only for a run on the scoreboard, else 404 | `test_every_kind_of_run_opens_through_every_address` |
| R7 | Run the replay check on an empty trace | It fails | `test_an_empty_trace_is_a_problem_and_not_a_pass` |

### Live on the current code

2026-12-23, 16:31 to 17:14 UTC, `claude-sonnet-5-6` through the `claude` program, a local Dapr, no Nasiko and no Catalyst; [`runs/local-live.json`](../runs/local-live.json). In every run 162 orders went out, none twice, in one workflow instance; line 131 was the only one asked about before ordering, and it was split 120 and 380. The late parts, lines 2 and 44, had cards of their own, except in R5. The simulated supplier's status is always "Active", so the model was not asked to read one. The same cases passed on the code before an acknowledgement was read a second time; they are in the file under `on_earlier_code`.

| Case | What happened in the run | Result |
|---|---|---|
| N1 | No crash | Finished, clear to start |
| N2, R1 | Killed right after the order for line 123 was sent | Finished, clear to start; the kill came at a set point, not from the button |
| R2 | Killed again while the new worker recovered | Finished by a third worker, clear to start |
| R3 | The supplier was off for 20 seconds at the restart | Finished, clear to start |
| R4 | The manager answered while the worker was down | Finished, clear to start |
| R5 | Started on the old workflow code, finished on the new | Finished on its old path, which ends with the orders and does not check whether the build can start |

In the cases above every acknowledgement has its price in a field, so they do not test how a note is read. For that there was one more run without a crash, in which the supplier confirmed five lines in words:

| Line | What the supplier wrote | What the run did |
|---|---|---|
| 10 | A plain confirmation of the price | Read twice, no card |
| 20 | The price, and which gate the driver should use | Read twice, no card |
| 30 | The price, and whether it may ship a week later | Read twice, a card for the manager |
| 40 | Two prices to choose from | A card for the manager |
| 50 | The price, but the order goes on only after our signed drawing | A card for the manager |

The simulated manager answered all three cards with "dispute", and the run finished, clear to start. The five notes were written for this run and sent by the simulated supplier with a small change outside this repository. [Blind-22](../exams/README.md#blind-22-acknowledgements-with-the-second-reading) says how well notes are read; this run says that the answers reach the manager.

## For the owner to decide

Settled since: [what a restart does to answers and orders](adr/0015-answers-and-resends-after-a-restart.md).

- When manager and deputy are both silent the line expires. May anyone else answer?
- The director's limit is USD 5,000 in the agent and USD 100,000 in the browser app. Should they be one number?
- Should a run be accepted before a real supplier has taken a test order?
- Who, other than the author, will go through this list?
