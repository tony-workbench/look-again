# A minimum order above the need is paid in full

Status: in force. Decided by the project. Written down 2026-12-22.

**Question.** Two suppliers offer a part. The cheaper piece price comes with a minimum order above what the build needs. Which one is cheaper?

**Decision.** The one that costs least in all (rule 7), with the whole minimum order counted. The line is ordered there, in those pieces. Before the signature the manager sees the line, the need, the larger quantity and the extra money, and the approval is for the larger quantity (rule 5).

**Why.** The plant pays for every piece that is delivered, not for the ones it uses.

**What follows.** Pieces to spare never hold up the build: a line is late only when pieces the build needs are late. Runs that began before this rule finish on their old path (`full-cost` in `lookagain/workflow_base.py`). In the recorded runs every minimum order is 1, so every recorded pick is the same under both rules.
