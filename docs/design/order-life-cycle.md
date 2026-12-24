# The life of one order line

![States of one order line: to order, allowed and recorded, request out, confirmed; an order without an answer is looked up, what stays unknown goes to the manager](order-life-cycle.svg)

The promise is: **one line, never two orders.** Orders are the only thing here that cannot be taken back, so this part has a model of its own besides the example tests.

## The states

| State | In Relate | At the supplier | Code |
|---|---|---|---|
| To order | nothing | nothing | `place_order` in `lookagain/activities_order.py` |
| Allowed and recorded | `sent`, no result | nothing | `_may_send`, `graph.order_begin` |
| Request out | `sent`, no result | none or one | `_send` |
| Look it up | `sent`, no result | none or one | `settle_unknown` |
| Not known | `sent`, no result | none, as far as one can see | `_after_no_answer`; the wait is `confirm_order` in `lookagain/workflow_lines.py` |
| Confirmed | the supplier's order number | one | `_placed` or the lookup's repair |
| Not ordered | no result | nothing | the result `refused`, `expired` or an unanswered question |

A supplier that says "being processed" counts as having the order: it is recorded as pending and never sent again. Contradictions (two orders, another part, an order that disappears) end in an error for a person.

## How it is checked

`tests/test_docs_order_model.py` does two things. It runs with the test suite.

**A search over the model.** The states above, the network and the manager are written as a small state machine of about 70 lines. A breadth-first search in plain Python visits every state that can be reached: up to three sends, any number of kills, an approval that runs out at any moment, and requests that land or get lost at any moment. In all 107 states:

- the supplier holds at most one order;
- a line marked confirmed has exactly one;
- nothing is sent without an approval, or while the supplier already has the order;
- the end can still be reached.

It is an exhaustive search of a small model, not a TLA+ proof, and it leaves out Stop, split lines and two workers at the same moment. Those have tests in `tests/test_safety.py`, `tests/test_breaks.py` and `tests/test_core_supplier.py`.

**The real code on the same events.** The real `place_order` runs through 320 scripts: two sends that are each answered, land without an answer, get lost, land late, are refused, or are cut off by a kill, with kills before and after them. None makes two orders. The same crash without the lookup does make two, so the check can fail.

## What the promise rests on

Take one of these away and the search finds what goes wrong:

| Needed | Without it |
|---|---|
| A line marked `sent` is looked up before anything goes out | Sent and landed, worker killed, sent again: **two orders** |
| A request lands, or is lost, before the last lookup (0, 1, 2 and 4 times the time limit, about 21 seconds) | Sent, worker killed, nothing found, sent again, the first one lands after all: **two orders** |
| The manager is right about what the supplier has | "The supplier has it" when it does not: the line counts as confirmed and is **not ordered**. "Send again" when it has it is harmless: the lookup finds it |

The second row is a real limit, and the test `test_the_known_gap_a_request_that_lands_after_the_last_lookup` keeps it in view. After a *timeout* the manager is asked before anything goes out again; after a *kill* the line is sent again as soon as the lookups find nothing. A supplier with a key for repeated requests would close it.

## When the code changes

Change the model in the same commit when a state, a check before a send or a wait changes, then the table and the figure here.
