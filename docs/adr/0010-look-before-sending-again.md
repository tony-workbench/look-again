# An order without an answer is looked up, not sent again

Status: in force. Decided by the project. Written down 2026-12-21.

**Question.** What happens after a crash or a timeout in the middle of an order?

**Decision.** "Sent" is written before the request goes out. A line with that note and no result is looked up at the supplier at 0, 1, 2 and 4 times the time limit. Found: recorded, nothing is sent. Not found after a timeout: the manager is asked. Not found after a crash: sent.

**Why.** This supplier has no key that would make a second request harmless. Sending again buys twice; never sending again leaves a hole in the bike.

**What follows.** It rests on a request arriving, or being lost, before the last lookup. One that lands later makes a second order. [The state model](../design/order-life-cycle.md) shows the exact path. With a supplier that takes such a key, the key is the better answer.
