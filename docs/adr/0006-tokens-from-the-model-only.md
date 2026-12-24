# Tokens come only from the model's own count

Status: in force. Decided by the project. Written down 2026-12-21.

**Question.** What is shown when no token count exists?

**Decision.** Nothing: the field is `null`. Tokens are never estimated from characters.

**Why.** An estimate beside real counts looks like one. The stand-in uses no tokens, and some answers come without a count.

**What follows.** Totals can be too low when a service sends no count; the call is still in the trace.
