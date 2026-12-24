# How a needless re-run and overspend are counted

Status: in force. Decided by the project. Written down 2026-12-21.

**Question.** When does a repeated call or a price count as harm?

**Decision.** A *needless re-run* is a call after the crash that repeats one from before it for the same line, without a recorded reason (a changed fact, a missing record). An order sent again always counts. *Overspend* is what was charged for a line minus what the manager approved for it: pieces x price x (1 + approved variance).

**Why.** Reading a price again because an approval depends on it is work, not waste. A price rise the manager allowed in advance is not overspend.

**What follows.** The counts come from the trace and the supplier's order book, in Python and again in Cypher. They depend on the reason codes in the trace, so a new reason code is a change of this decision.
