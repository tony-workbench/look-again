# The supplier is simulated

Status: in force. Decided by the project. Written down 2026-12-21.

**Question.** Which supplier does a run order from?

**Decision.** A simulated one (`lookagain/distributor.py`), with a primary supplier and a second approved one for some lines.

**Why.** The crash has to hit at an exact point, and the same changes (stock, price, a lost answer) have to happen to all four ways of working. A real supplier can do neither, and every test would place real orders.

**What follows.** No result here says how a real supplier behaves. Its interface is our own design. Every page and document that shows a number says it is simulated.
