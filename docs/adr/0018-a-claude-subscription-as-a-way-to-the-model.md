# A Claude subscription is one more way to the model

Status: in force. Decided by the project. Written down 2026-12-22.

**Question.** Can the four model jobs run without an API key, on the Claude subscription of the person at the computer?

**Decision.** Yes, with `LA_MODEL_VIA=claude-cli`. Each call starts the signed-in `claude` program once, with the prompt on standard input and with no tools, settings or keys ([how it works](../how-it-works.md)). When the subscription's limit is reached, nothing else is asked instead. An exam stops and goes on later. A purchase run holds as if Stop were pressed, also when the account behind another service is empty.

**Why.** Before, a run met an empty account by using the plain rule for every line that was left. That looks finished and is not what was asked for. A limit ends by itself or a person tops the account up, and the run can wait for that: for `LA_HELD_LIMIT_S` in all, 15 minutes unless it is set higher; then it ends as not finished.

**What follows.** The recorded runs and the exams up to blind-17 were made with Gemini. Claude's scores stand beside theirs, never in one sum. The program adds a few lines of its own to the prompt and changes with its version, so an exam says which version answered. It would also attach a file that a prompt names after an "@", which a supplier's note must never do: that is switched off, and a real call showed it.
