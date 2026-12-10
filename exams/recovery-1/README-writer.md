# recovery-1: crash-and-recovery blind set (40 cases)

Written blind: no code, runs or other exam sets were opened.

What the cases cover:

- Single kills at every point kind, on early, middle and late lines: `read` (3, 87, 158), `before_send` (2, 74, 161), `after_send` (9, 103, 147), `handoff` (57 with a 7% price rise).
- Kills in every line-matcher batch 0-8 (0, 4, 8 alone; 1, 2, 3, 5, 6, 7 combined with other faults).
- Two and three kills in one run, including adjacent lines (66/67) and the same line crashing at several steps (118 twice, 96 three times).
- A new worker killed right after it comes up (`kill_on_restart`), alone and with a long outage, a waiting card or a handoff kill.
- Kills with the supplier answering 503 (15-60 s), including the supplier staying down after the worker is back.
- Kills with lost orders (`lose:order`, K = 1-3), late-answering orders that still land, and a hanging offer read.
- The worker down a long time (75-120 s), with lines changing at the supplier and with every approval running out.
- Kills while a card waits on the manager for each changing line (131, 140, 123).
- Stop pressed at restart, while line 131's card waits, and when the breaker trips, with and without a kill while stopped.
- Prices raised in acknowledgements (2-20%) with a handoff kill on the same line, including changed line 131 and two handoffs in one run.
