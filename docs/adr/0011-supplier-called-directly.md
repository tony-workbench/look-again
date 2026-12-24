# The activity calls the supplier directly

Status: in force. Decided by the project. Written down 2026-12-21.

**Question.** Should the call go through Dapr's service invocation?

**Decision.** No. The activity makes the HTTP call itself.

**Why.** Through Catalyst it took 713 ms in the development set-up against 23 ms directly ([how it works](../how-it-works.md)). That was one reading, not a measurement; over hundreds of calls it would add minutes.

**What follows.** Retries, waits and time limits for the supplier are ours, in `lookagain/supplier.py`.
