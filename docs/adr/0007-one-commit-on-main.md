# `main` holds one commit

Status: in force. Decided by the owner. Written down 2026-12-21.

**Question.** How is the history of the public repository kept?

**Decision.** As one commit, replaced by a push with a lease (`scripts/publish.py`). Only the owner's yes starts it. There are no release branches.

**Why.** The owner wants readers to find one finished state, not a diary.

**What follows.** There is no way back in the history. So each publication keeps the old commit as a bundle in `runs/releases/` and writes both ids into [releases.md](../releases.md). An old checkout could overwrite a newer site, so the push checks what `main` holds first. Reasons for a change are kept in these files, in [cracks.md](../cracks.md) and in [the designs](../design/README.md).
