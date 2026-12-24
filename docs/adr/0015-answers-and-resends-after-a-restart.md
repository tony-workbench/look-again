# What a restart does to answers and orders

Status: in force. Decided by the project. Written down 2026-12-22.

**Question.** The worker was down. What happens to an answer given meanwhile, and to an order that was on its way?

**Decision.** An answer given while the worker is down is refused, the page says so, and the person answers again. An order cut off by a crash is looked up four times and, when it is not found, sent again without a question. One limit counts the retries of all lines together. Who acts on each rule is the table in [purchasing.md](../../policy/purchasing.md#who-acts-and-what-follows).

**Why.** A kept answer could reach a question that has changed since. After a crash there is no sign that the supplier was slow, and asking about every cut order would put a person back into every restart.

**What follows.** A request that lands after the last lookup makes a second order; [the state model](../design/order-life-cycle.md#what-the-promise-rests-on) shows the exact path.
