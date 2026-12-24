# Words used here

One meaning each, in the code, the documents and the pages.

| Word | Means |
|---|---|
| **Acknowledgement, ack** | The supplier's own note that it took an order, with a price. It can come late, twice, or in free text |
| **Approval, receipt** | What a person allowed for a line: supplier, pieces, highest unit price, until when. In the code it is called a receipt; the supplier's proof is an *order* |
| **Approval package** | Everything the manager signs on: each line's offer, what it was compared with, the reason, each supplier's delivery record |
| **Ask, card** | One question to a person, with options written by code. An ask is the record, the card is what the person sees |
| **Baseline** | The run without a crash (`s0-look_again-baseline`; each way has its own); in a plan, the commit it starts from |
| **Blind set, seen set** | Exam cases nobody has tuned on, run once; after any change made because of it, the set is seen |
| **Boot** | One start of the worker process. A run with one crash has two |
| **Breaker** | A limit that presses Stop by itself: too much money, too many orders, errors or tokens, or an order outside its approval |
| **Clear to build** | Every piece of all 161 lines has arrived |
| **Deputy** | Who answers when the manager or director has not, 4 hours after the question |
| **Fingerprint** | A short hash. Of an offer: price, stock, lead time, packaging and minimum order, so a change shows |
| **Guard** | The rules and breakers around a send. On for Look Again, off for the three other ways |
| **Instance** | One run of a Dapr workflow, with its history. After a crash the same instance goes on |
| **Kept step** | A step whose result came from the history after a restart, not done again |
| **Line** | One row of the parts list, 1 to 161 |
| **Lookup** | Asking the supplier whether it has an order, by purchase order number and line |
| **Needless re-run** | A call after a crash that repeats one from before it without a reason |
| **Overspend** | What was charged for a line above what was approved for it |
| **Plain resume, restart, re-approve** | The three other ways to go on after a crash ([decision 3](adr/0003-four-ways-of-working.md)) |
| **Plain rule, stand-in** | What answers when the model does not, or its answer fails the check. Marked `fallback` in the trace |
| **Purchase order, PO** | The whole order for one build; it has 161 lines |
| **Red line** | Something that must never have happened in a run: an order twice, over the approval, at a price nobody approved, or a silent backorder. Counted afterwards |
| **Replay** | Reading a run's trace and making every decision again, without any service |
| **Rulegate** | The program that answers allow, do first, ask or block for each order, from `policy/purchasing.json` |
| **Run** | One purchase from start to end, with its folder in `runs/` |
| **Send, resend** | A request that places an order; the same order requested again. A resend after a timeout needs the manager's answer; after a crash it needs four lookups that found nothing, and nobody is asked |
| **Span, trace** | One recorded step; all steps of a run in order, each carrying the hash of the one before |
| **Stale** | Of an approval: something it rested on has changed. Of a record: written by an instance that is not this run's |
| **Stop, Resume** | The one switch that holds every order and model call; only a person presses Resume |
| **Variance** | The price rise a line may have without a new question |
| **Witness** | Nasiko's copy of the trace, which shows a record that was changed or removed here |
| **World** | One run's own copy of the simulated supplier: offers, orders, and what goes wrong |

New words come in with the change that needs them. Two words for one thing are a fault; report them.
