# How Look Again works

The README says what it does and how to run it. This page has the detail behind each claim.

**Scope and status.** Look Again takes one purchase order from its parts list to the week the build can start. The supplier and the people who answer are simulated. The recorded runs went through every step below on Diagrid Catalyst on 2026-12-09; the code has changed since, and the changes are tested but in no recorded run ([what ran, and what did not](results.md#what-ran-and-what-did-not)).

- **Interfaces:** every route, its body, its answer and who may call it: [api.md](api.md).
- **Contract:** the steps (§0), the rules (§1.4) and who signs (§8.2). What must be true at the end: [acceptance.md](acceptance.md).
- **Recovery:** retries (§3), the local Dapr limit (§6) and Stop (§7.1).
- **Boundaries:** what the model may do (§1.5), what leaves the machine and for how long ([services-and-data.md](services-and-data.md)).
- **Verification:** the trace, its replay and the exams (§7.3 to §7.6).

## 0. Every step and what runs it

Look Again is one durable workflow. Every step below is a piece of Dapr Workflow on Diagrid Catalyst: an activity whose result is kept in the instance's history, a durable timer, an external event a person raises, a child workflow, a fan-out, a retry policy, a patch, continue-as-new, or the pause and resume Dapr itself offers.

A worker that dies at any step comes back to the same instance and carries on from the history. Nothing already done is done again.

The one call that goes straight out is the request to the supplier, which stands for another company's API. It is still made inside an activity, with a lookup first wherever sending it twice would cost money.

| Step | What happens | Workflow piece | Service |
|---|---|---|---|
| Run the purchase | One instance per PO, from the parts list to the first bike | Workflow instance; its history is the run | Diagrid Catalyst |
| Read the offers | Each line's offer, and the second approved supplier's where there is one | Fan-out of activities (`when_all`), each with a retry policy for reads | Diagrid Catalyst |
| Pick an offer for each line | Code picks the offer by rule 7 (`rules.pick_offer`); the line matcher words the reason | One activity per batch of 20: a batch that finished is never asked again | CrewAI, Nasiko |
| Build the approval package | The chosen offer, the offers compared, the reason, each supplier's delivery record | One activity; its result stays in the history, so the manager sees the same package after a crash | Relate |
| Ask for signatures | Manager, then director; a reminder, then the deputy, then expiry (rule 8) | External events raced against three durable timers | Diagrid Catalyst, Relate |
| Remember | Offers read, approvals, "order begun", answers, deliveries | Activities that write; the history says which finished | Relate, Nasiko (MCP gateway) |
| Decide each order | Allow, do first, or block, naming the rule | Called inside the order activity, before the supplier is | Rulegate (its store is an embedded Relate database) |
| Send an order, look one up | The order goes out; an unanswered one is looked up before it is sent again | Activity without Dapr retries; the lookup is the retry | Diagrid Catalyst, the supplier |
| Ask about a changed line | The card writer words one card; the manager answers; the director signs too above USD 2,000 | Child workflow per line, with its own timers and events | CrewAI, Nasiko, Diagrid Catalyst |
| Read the acknowledgements | The supplier publishes them; the reader reads the price | Pub/sub into an activity (asked of the supplier while Catalyst's request quota is used up); a card for a price above approval is a durable handoff | Diagrid pub/sub, CrewAI, Nasiko |
| Follow the deliveries | Once a week, what arrived and when the rest comes | Child workflow: a durable timer per week, continue-as-new each week | Diagrid Catalyst, Relate |
| A part arrives too late | One question per late part: pay to expedite, or start later (rule 9) | Child workflow per part; the expedite is looked up before it is paid | CrewAI, Nasiko, Diagrid Catalyst |
| Clear to build | Every piece in: the build can start, in the week the run says | The tracker's result, returned to the instance that started it | Diagrid Catalyst |
| Carry on after a crash | A new worker replays the history; Relate says what went out | Replay from history | Diagrid Catalyst, Relate |
| Stop and Resume | One switch for every worker; every instance paused | Dapr's own pause and resume, a switch in the key-value store | Diagrid KV, Diagrid Catalyst |
| Breakers | Too many orders, errors or tokens: they pull the same switch | Same pause | Diagrid KV |
| Upgrade a running workflow | An old instance keeps its path; a new one takes the new steps | Workflow patches (`is_patched`): `retry-safe-reads`, `crew-tasks`, `escalation`, `approval-package`, `clear-to-build` | Diagrid Catalyst |
| Record and check | Every step a span; the replay check compares the trace with Nasiko's copy and decides again | The history, the trace and its witness | Nasiko, Relate |
| Red lines | Four Cypher queries over the run's graph | Read after the instance finished | Relate |
| Test the model | Exam sets through the same agents and router | Run the same activities' model calls | CrewAI, Nasiko |

The activity calls the supplier directly, not through Catalyst's service invocation. One reading in development gave 713 ms through Catalyst against 23 ms direct. The number of calls and errors was not saved, so it is a hint and not a performance result ([decision 0011](adr/0011-supplier-called-directly.md)).

## 1. The services in detail

### 1.1 Diagrid: the run survives the crash

The buyer is one Dapr Workflow, `purchase_run` (`lookagain/workflow_run.py`; `workflow.py` registers the workflows and `activities.py` lists the activities; Python SDK `dapr` 1.19). The recorded runs ran on **Diagrid Catalyst** (project `look-again`, app ID `look-again`, region `diagrid-aws-eu-west`); the same code runs on a local `daprd` sidecar for development. Only environment variables differ: `scripts/catalyst.sh` runs the harness under `diagrid dev run`, which sets `DAPR_GRPC_ENDPOINT`, `DAPR_API_TOKEN` and `DAPR_APP_ID`, and every worker the harness starts or restarts inherits them.

What Diagrid does in the run, and the Dapr feature behind it:

- **Durable progress, same instance.** Each line's read and order is an activity. After the kill, Catalyst replays the history and the workflow continues from line 123 in the **same instance ID**. Steps replayed from history are recorded as "kept" in the trace, never run again.
- **At-least-once activities made safe.** Catalyst runs an activity again if its result was not recorded. `place_order` therefore writes an "order begun" record in Relate *before* sending, and on any rerun looks the order up at the supplier instead of sending blind (`MUST_LOOKUP` → `REPAIR`). On one machine a second delivery of the same order activity waits for the first (a file lock in `runs/locks`) and then finds its record.
- **Waiting for a person.** Approval cards are external events (`wait_for_external_event`) raced against durable timers (`when_any`): a reminder after 2 h, the line dropped after 8 h. The wait survives the crash; Catalyst's record shows the timers and the raised events.
- **Fan-out under a rate limit.** Offer reads run in parallel batches (`when_all`); 429s are retried with the server's `Retry-After`.
- **A child workflow per changed line**, so the line-131 decision has its own history.
- **Retries only where they are safe.** Reads that change nothing (`expand_bom`, and `read_offer` before an approval) carry a Dapr `RetryPolicy` (3 attempts, 1 s doubling to 8 s), so Catalyst itself retries them. Orders, approvals, receipts and cards never get one: a test reads the workflow files and fails if any of them does. A timed-out order is looked up instead (§3).
- **Stop pauses the workflow too.** Stop (§7.1) pauses every running instance of the run with Dapr's own `pause_workflow` (the purchase run and each line waiting on the manager; a pause does not reach child workflows by itself) and Resume resumes them, so Catalyst shows them `SUSPENDED` and schedules nothing in between. The file switch still holds a step that was already running.
- **Acknowledgements by pub/sub.** The supplier publishes its acknowledgements to one topic, `acks`, on Catalyst's managed pub/sub component (`pubsub`), as its own app identity (`supplier`).
  - The managed broker allows ten topics, so not one per PO or per sending.
  - Late ones come last and out of order, and one comes twice.
  - `reconcile` subscribes before it asks the supplier to send. It is a Dapr streaming subscription, so no inbound endpoint is needed.
  - It keeps only the messages that carry this PO and the id of this sending.
  - It confirms every message to the broker as it reads it, so one left from an earlier sending or a killed worker is dropped for good.
  - It keeps waiting while such old messages are still draining. A topic once held hundreds that a fixed wait ran out on.
  - It asks for a new sending once if any is missing. The supplier answers at once and publishes on its own thread.
  - The wait is counted in real seconds per message, since a remote sidecar's round trip does not shrink with the demo's time scale.
  - A worker killed meanwhile simply asks for a new sending when it comes back.
  - The trace records `arrived_by: pubsub`.
- **What the recorded runs did instead.** Every recorded run in this repo comes from after Catalyst's monthly request quota for pub/sub and the key-value store ran out (HTTP 429), so in all of them the buyer asked the supplier for its acknowledgements (`arrived_by: asked` in every trace) and the file switch held Stop. Each write Catalyst refused is kept on the machine that ran it, in Dapr's own formats (`runs/catalyst-outbox/`, not in this repo), for `scripts/catalyst_archive.py upload`.
  - Only when pub/sub is not reachable, or a sending is still incomplete after the second try, does it read them by asking, as before.
- **Versioned workflow code.** The retry policy above is a patch (`ctx.is_patched("retry-safe-reads")`).
  - So are the crew's tasks (`crew-tasks`, §1.5: a match batch per activity and the card for an acknowledgement above its price). Both are checked once at the start of each workflow.
  - An instance that started on the older code keeps the older path after a new worker resumes it. One started after gets the retries.
  - `python -m lookagain.harness --upgrade` starts a run on the older code (`LA_WORKFLOW_VERSION=1`), kills it and resumes it on the current one. The trace records which path each instance took on each worker.
  - In `runs/s0-upgrade` the parent instance took the old path on both workers (`patched` false). Only the line-131 child, started after the upgrade, took the new one (`test_the_upgrade_run_kept_the_old_instance_on_its_old_version`).
  - A patch checked for the first time after a pause made Dapr's replay disagree with the history and stall the instance ("Patch mismatch"; found by a break_it case). That is why the check comes first.
- **A live status.** The run sets its custom status as JSON (phase, lines ordered, lines asked, held, waiting and refused); Catalyst shows it on the instance, and the result file keeps the last one.
- **Operator view.** Each result file names the Catalyst run and the command that shows it; `catalyst.json` is that record (status, timing, its count of history events, and the type and name of each event it returned), kept without inputs or credentials.

### 1.2 Relate: the run's memory

Relate (relatedb.ai, an embedded Cypher graph database) holds the run in one store, `runs/graph`. `scripts/stack.sh` starts two processes on it:

- `relate serve --bolt 7687 --http 7474`: the **writer**. The workflow talks to it with the standard Neo4j Python driver over Bolt.
- `relate serve --read-only=live --mcp 7688`: a **read-only MCP server** that tails the writer's commits. It offers only `read_cypher` and `get_schema`, so whatever reads through it can see every record and change none. `lookagain/memory.py` refuses a server that offers any other tool, and waits until the read it just wrote is visible before it answers.

Nodes: `Bike`, `PO`, `BomLine`, `Part`, `Distributor`, `Offer`, `Receipt`, `ApprovalPackage`, `Approver`, `Order`, `Delivery`, `RefDes`, `Ask`, `Decision`, `RuleLine`, `Document`, and `DistOrder` (the supplier's confirmed orders, mirrored for scoring). Every Rulegate answer before an order is a `Decision` node: `ABOUT` the line, `ON_READ` the offer read it judged, `BY_RULE` the line of `policy/purchasing.md` it named (`IN` that document), and the order it let go is `ALLOWED_BY` it. What the graph is used for:

| Question | When | Query |
|---|---|---|
| Was this line already sent? | before every order, and first thing after a restart | `Q_ORDER_GET`; `Q_ORDER_BEGIN` writes "sent" before the call, `Q_ORDER_COMPLETE` uses `MERGE` so a half-written record is completed, never duplicated |
| What did the manager approve? | after a restart, before ordering | `Q_RECEIPTS`: the newest receipt per line |
| What moved while the worker was down? | audit, and as a cross-check | each offer read `SUPERSEDES` the one before it for the same line and supplier; `Q_CHANGES_SINCE` walks that edge. In the recorded run it finds exactly lines 131 (stock 2,000 → 120) and 140 (price +4 %), the same lines the workflow found on its own |
| Who else can supply this part? | writing the manager's card | `Q_ALTERNATES`: other approved suppliers of the same part |
| Why was this line handled this way? | the model's context for the card; audit; the demo's "how it knew" step | `Q_WHY`: one multi-hop walk from the line to its part, approvals and approvers, every offer read and what it replaced, Rulegate's decisions with the rule lines they named, the questions to the manager and their answers, and the orders with the decision that allowed each. The code reads it through the read-only MCP server and puts it in the model's prompt; the demo draws line 131's path from the same read |
| Find a part by words | the crew's one tool; `/api/search/{run}` in the operator console | `Q_SEARCH_PARTS`: one statement that runs Relate's full-text index and its vector index (cosine, 512 dimensions, Rulegate's hashed word-and-letter-piece vectors: no model, no key) and fuses the two rankings by reciprocal rank. "batteries" finds the battery pack although no word matches; nonsense finds nothing. It uses no `CALL`, so the read-only MCP server runs it |
| Did anything break a red line? | scoring | four Cypher queries over the confirmed orders, checked against the same numbers computed in Python |

Without the graph, in flat tables:

- **What moved:** an offers table has one row per read, so "what replaced what" becomes a self-join on line and supplier ordered by read time, and a read repeated after a crash looks like a change unless every query remembers to drop it; here the replacement is an edge, `SUPERSEDES`, written when the newer offer is read.
- **Why this line:** the answer spans about ten tables (line, part, approvals, approvers, offers, decisions, rule lines, questions, answers, orders), and a join left out drops part of the reason without any error; `Q_WHY` is one path from the line outward, which the read-only MCP server can run as it is.
- **Red lines:** here the graph helps least. The four counts are plain groupings over the supplier's orders and the newest approval of each line, which a table does just as well; what the graph adds is that each order points to the Rulegate decision that allowed it (`ALLOWED_BY`), so `Q_WHY` can show which rule let a line through.

### 1.3 Nasiko: what happened, span by span

Every supplier call, Relate query, model call, repair and kept step is written to `runs/<run>/trace.jsonl` and sent to a **Nasiko** server as an OpenTelemetry span (OTLP/HTTP, `lookagain/trace.py`). The recorded runs went to a self-hosted Nasiko server (its open-source Docker Compose stack, `scripts/nasiko.sh`); Nasiko Cloud works the same way with its endpoint.

- **One Dapr instance is one Nasiko trace.** The trace ID is derived from the Diagrid instance ID, so either one finds the other; every span also carries `session.id` and `dapr.workflow.instance_id` set to the instance ID.
- **One span per worker boot** under the run's root span; the killed boot is marked as an error ("worker killed (SIGKILL)"), and everything after it hangs under the next boot.
- **Retries and failures are error spans** (status ERROR, with the reason: `RATE_LIMIT`, `TIMEOUT`, a refused call), so Nasiko marks exactly where a tool call failed or was retried.
- **Model calls carry the GenAI attributes** Nasiko reads for tokens (`gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`). Prompts and answers are never exported, only their sizes.
- **Nothing is lost when the worker is killed.** The worker sends spans as they happen; a worker killed with SIGKILL cannot send what it had queued, so when the run ends the harness sends the root, the boot spans and every recorded span again. Each span's ID is stored with its record in `trace.jsonl`, so the copy sent live and the copy sent again are the same span, and the read-back counts it once.
- **Model calls through Nasiko's LLM router.** With `LA_MODEL_VIA=nasiko`, every model call goes to Nasiko's OpenAI-compatible router as the look-again agent.
  - Its config pins the model on a custom provider, `lookagain/fal_openai.py`, a local OpenAI-compatible front: for `gemini-4-hydrogen` it asks the same fal.ai endpoint, for a `claude-*` model the `claude` program.
  - Each call carries the instance's `traceparent`, so the router's own span, with the tokens it counted and the USD it priced, sits under the run's trace.
  - The run's own model spans then leave the token counts to the router's spans, so nothing is priced twice.
  - Nasiko has no price for a custom provider's model and marks that cost as estimated.
- **Model calls paid by a Claude subscription.** With `LA_MODEL_VIA=claude-cli`, each call starts the `claude` program that is signed in on this computer (`lookagain/claude_program.py`).
  - It gets the prompt on standard input, our system prompt, an empty working folder and no tools, MCP servers, settings or saved session. No key reaches it, and an answer that a key paid for is refused.
  - A file named after an "@" in a supplier's text is not attached; the program would do that by itself.
  - At most three calls run side by side in one process. Tokens and the model's name come from its own report.
  - At the subscription's limit nothing else is asked instead: a purchase run holds as if Stop were pressed and asks again after Resume (it is given up after `LA_HELD_LIMIT_S`), and an exam stops with its answers saved.
- **Memory reads through Nasiko's MCP gateway.** Once set up (`python -m lookagain.nasiko setup --apply`), `lookagain/memory.py` reaches Relate's read-only MCP server through Nasiko's MCP gateway, which records every tool call. The client still refuses a gateway that offers any tool besides Relate's two read tools (and the gateway's own account-connect tool, which it never calls).
- **Read back.** `python -m lookagain.nasiko <run>` asks Nasiko's own API (`GET /api/observability/trace/{trace_id}`) for each trace and writes what Nasiko kept to `runs/<run>/nasiko.json`.

What Nasiko kept for the Look Again run, read back from its API:

- 3,395 spans (every Rulegate note and check, every crew agent's task).
- 38 marked as errors (37 rate-limit retries and the killed worker).
- The same Gemini token totals as the run's own record.
- Each router call placed under the crew agent whose task it served. The line matcher's 9 calls, 26,032 tokens, all came before the kill. The card writer's 3 calls came after it, so nothing the matcher finished was asked again.
- Every span under one trace derived from the instance ID.

The line-131 card's child workflow (`<instance>-L131`) reports into the same trace.

### 1.4 Rulegate: every order checked against written rules

[Rulegate](https://github.com/tony-workbench/rulegate) checks an agent's next action against its owner's rules on a Relate graph and answers allow, do first, ask or block, with the rule, the file and line it is written in, and the incident behind it. Look Again uses it for every order of a Look Again run (`lookagain/rules.py`); the three other ways keep their own logic, since they are what Look Again is measured against.

**The rules.** `policy/purchasing.md` states nine rules for people:

- Six are on orders, which Rulegate decides.
- Rule 7: parts are needed within 3 weeks of the order, and the offer that costs least in all is taken: a minimum order above the need is paid in full. Code picks each line's offer by it (`rules.pick_offer`, `full_cost`), and the line is ordered there, in those pieces. The line matcher's question quotes it too, for the reason; a reason given for another offer is replaced by the plain one.
- Rule 8: who may sign. Rulegate checks it on every order (`approver-has-authority`).
- Rule 9: pay to expedite only after the manager's answer for that line (`expedite-after-answer`) (§8).

`policy/purchasing.json` is the same rule set for Rulegate (kinds of action, the rules, where each is written, the incidents behind them). The incidents are the failures of ways 1 and 2 in the recorded runs. A test checks that every rule's text is on the line it names.

| Rule | Effect | Kind of action it governs |
|---|---|---|
| 1 Order only under an approval that still covers the line | require first: `approve` | `order.place` and every kind under it |
| 3 Look an order up before sending it again | require first: `order.lookup` | `order.resend` |
| 4 Never order again what the supplier confirmed | forbid | `order.again` |
| 5 Never order more, dearer or elsewhere than approved | forbid | `order.outside` |
| 6 A rise inside the variance: order it, tell the manager | guide | `order.place.price_rise` |

Rule 2, what makes an approval stale, is the kinds of change under `offer.change` (the parent marked `changes` in the rule set): `offer.short`, `offer.eol`, `offer.status` (a life-cycle status that is not clear), `offer.terms`, `offer.price_up` and `approval.expired`.

**The history.** Each run has a Rulegate store of its own, `runs/<run>/rules` (Relate, embedded). Targets are paths: `''` is the PO, `131` a line, `131/dk` the line at one supplier.

Into it go:

- the manager's approval of the PO (at `''`);
- each answer for a line (at the line);
- each change read before ordering, each expired approval, each lookup and each order as it goes out (at line/supplier). An order is recorded just before the request is sent, so a worker killed mid-send has to look the order up again.

Whether an approval covers an order is Rulegate's walk up that path tree to the newest approval. Whether it is stale is a walk along its `STALES` edges from changes inside the order's target. A change at `131/dk` makes the PO's approval stale for `131/dk` and nothing else.

An order sent leaves its approval whole (the kind is marked like a delete that leaves its backup whole). But it uses up a lookup, so a line killed twice is looked up twice.

**The decision, acted on** (`place_order` in `lookagain/activities_order.py`): allow sends, after the spend and order-rate breakers; do first `order.lookup` looks the order up, records the lookup and asks again; do first `approve` sends the line back to the manager, with what changed on the card and the rule on the phone inbox; block on rule 4 records the order as already there, and any other block trips `outside_approval` and is never sent. Code only turns numbers into kinds (`rules.facts`, `rules.order_kind`); every decision is Rulegate's.

The worker opens the store once, on one thread (a Relate connection belongs to the thread that opened it); a worker killed with SIGKILL leaves the store unlocked and whole, and the new worker opens it with the history intact. Every event and decision is also written to the trace, which is how `replay.py` makes each decision again (§7.4).

### 1.5 CrewAI: the model work as a crew

The model has six jobs, done by five CrewAI agents (`lookagain/crew.py`, CrewAI 1.15). Every text it is sent is in `lookagain/prompts.py`, explained in [prompts.md](prompts.md).

| Job | Agent | Answer |
|---|---|---|
| Match lines | Line matcher | A one-line reason for the offer. It names an offer too, but the one ordered is the one code picks by rule 7 |
| Read an acknowledgement | Acknowledgement reader | The USD price the supplier's note confirms |
| Read what a note leaves open | Question reader | The words that take the order, and what each question and each other amount in the note is about, each with its words ([why](adr/0023-an-answer-that-asks-confirms-nothing.md)) |
| Read a status | Status reader | One of five values and a last order date, from a status text that is no plain code ([why](adr/0021-the-model-reads-what-a-status-says.md)) |
| Changed line's card | Card writer | The wording of the manager's question |
| Late part's card | Card writer | The wording of the question to expedite or start later |


- **Durability has one owner, Dapr.** Each task runs as a one-task crew inside the Dapr activity that needs it, the pattern of Dapr's CrewAI integration ([Agent integrations](https://docs.dapr.io/developing-ai/agent-integrations/); this and the links below opened on 2026-12-22).
  - The activities are one `match_batch` activity per batch of 20 lines, `reconcile` for the acknowledgements, and `write_card` and `ack_card` for the cards. A status text is read inside `read_offer`, or inside `write_card` for another supplier's offer; the value is kept beside the offer, so a replay and a new worker take the same one (`activities_status.py`).
  - Diagrid's packaged CrewAI runner (`diagrid.agent.crewai`, from the [`diagrid` package](https://pypi.org/project/diagrid/); [quickstart](https://docs.diagrid.io/develop/dapragents/crewai/crewai-durable-workflow)) wraps one agent and one task and calls its own model client (diagridio/python-ai at 5f7113e, `diagrid/agent/crewai/runner.py:108` and `workflow.py:303`). So it cannot carry this crew's model or checks.
  - A finished task is replayed from the workflow history and never asked again.
  - A task cut off by a kill is asked again as a whole. break_it: "worker killed while the line matcher works on batch 4 of 9" asks only that batch again, and the replay check finds no batch asked twice.
- **A handoff between agents.** When the acknowledgement reader reads a confirmed price above the line's approval, the workflow hands the line to the card writer (`ack_card`).
  - The card writer writes one card for the manager: dispute the price, or accept it. The order stands either way.
  - An answer that confirms no one price gets a card that code writes: the supplier leaves a choice of prices, names another currency and no dollars, sets a condition, only makes an offer, gives no price at all, or asks about the price, the currency, the quantity, the part, the date or the payment (`open_answers.py`). A question about something else, such as the gate or the labels, gets no card. The manager keeps the approved price or has the supplier asked; there is no "accept".
  - The card has a fixed ask id, so a card written again after a kill is the same card.
  - break_it: "the supplier confirms line 150 above its price; killed as the acknowledgement reader hands it to the card writer" passes only with exactly one card for line 150, answered once.
  - CrewAI's memory, planning, checkpoints, telemetry and tracing are off. The environment is set before CrewAI loads. With it unset, CrewAI calls home.
- **The same model, the same checks.** Each agent's model slot is a CrewAI `BaseLLM` that calls Look Again's own model (`model.py`), so every answer still passes the code's check and falls back to the plain rule when it fails. Each agent has its own model object, so its tokens are its own.
- **One tool, read-only.** The crew's only tool is `search_memory`, the hybrid parts search above, through Relate's read-only MCP server, for the acknowledgement reader and the card writer; the PO it searches is set by code. The status reader and the question reader have none: the text is all they need. Nor has the line matcher: every offer it weighs is in its task, and with the tool's instructions added, a batch of ten lines made a prompt the model endpoint answered with nothing (blind-7, see `exams/README.md`). No agent has a tool that writes, orders or approves; orders, card options and every price used for a check come from code.
- **Checked numbers.** A line's reason and a manager's card may only give numbers from structured data: a field's value, our own line, approval and history, code's options, or what a person reads straight off them (how many short, the price change, the line total). A supplier's text field counts only for its label (`EOL 2027-02-28`, `bag of 25`); a number written after it is the supplier's free text. An answer with any other number is asked again and, failing that, replaced by the plain rule.
- **Limits on what the model is sent.**
  - 20 lines in a batch;
  - supplier labels cut at 40 characters;
  - no status text over 600 characters: it counts as not clear, and the manager is asked;
  - the last 3 offer reads of a line on a card;
  - 5 parts from one search;
  - no acknowledgement over 6,000 characters: the plain rule reads it and a person looks.
- **An answer that is refused** has one reason in the trace: `empty`, `cut_off`, `not_json`, `wrong_shape`, `wrong_lines`, `duplicate_line`, `unknown_supplier`, `wrong_options`, `invented_number`, `price_not_in_note`, `not_in_the_text` or `note_too_long` (`lookagain/model_checks.py`).
- **One span per agent.** A model span carries `gen_ai.agent.name` and is named after the agent, so Nasiko shows each agent's calls and tokens, before and after the kill.

## 2. Recorded files

- `runs/s0-l9/result.json` — the three extra interruptions: crash at 123, a second crash while the line-131 card waits (an answer given while the worker is down is refused; the question stays open in Relate and the simulated manager answers again after the restart), the line-150 submit times out and is found by lookup, not resent. Completed in the same instance with three worker processes in 250.6 s (one run, 2026-12-09, code fingerprint `3038d8f8463c8d7e`, waits shortened 10 times); 162 orders (line 131 split across two suppliers), 56 rate-limit retries, 0 duplicates, all red lines 0. The "Four ways" page draws it as a timeline.
- `runs/s0-slow/result.json` — the manager is slow: the line-131 card gets a reminder at 2 h (demo scale) and the manager chooses the split after about 3.5 h; 162 orders, 0 duplicates. The first run of this case ordered line 150 twice; what changed is in [cracks.md](cracks.md#c1).
- `runs/scoreboard.json`: the four-ways table in [results.md](results.md#the-same-crash-four-ways), with the per-run breakdown.
- `runs/<run>/catalyst.json` — Catalyst's own record of the instance (status, timing, its count of history events, and the type and name of each event it returned); for the Look Again run it counts 1,394 events and returned 1,034 of them.
- `runs/<run>/nasiko.json` — what Nasiko kept, read back from its API.
- `runs/s0-look_again/relate.json` — every node of the run's PO in Relate and every link touching one, read with Cypher (`scripts/export_records.py`).
- `runs/s0-look_again/rulegate.json` — everything in the run's Rulegate store: the rules, each action it was told about, the incidents.
- `runs/s0-look_again/crewai.jsonl` — CrewAI's own record of each task (its `CrewOutput`: task, agent, usage). The model slot reports each call's tokens to CrewAI, so CrewAI's usage and the trace's agree.
- `records/break_it-runs.tar.gz`, `records/recovery-1-runs.tar.gz` — every break_it and recovery-1 run: trace, result, Catalyst's record, the span list Nasiko holds for it (`nasiko-spans.json`), the Rulegate store, and the supplier's own rows for that run (`scripts/pack_records.py`).
  - Unpacked into a folder of their own (`t=$(mktemp -d); tar xzf records/recovery-1-runs.tar.gz -C $t`, so the committed `runs/` stays as it is), `LA_RUNS_DIR=$t/runs python -m lookagain.replay <run> --nasiko-saved` checks each one again, and compares its trace with Nasiko's span list, without any service running.
  - Checked that way, 66 of the 68 runs pass. r1-23 fails its hash chain (records added after it was scored) and r1-33 lacks one record in Nasiko (the Resume record); both are the exam's own verdicts.
- `runs/<run>/result.json` — events, instances, worker boots, orders, calls and the manager log for each run.
- `runs/<run>/trace.jsonl` — every span, with the boot id that produced it (spans from an older boot are replays).
- Worker logs `runs/<run>/worker-N.log` (written by each run, not committed) show the kill (exit −9) and the new boot.

## 3. Retries and repeated external actions

### 3.1 What starts a side effect

| Side effect | Started by | Checked right before |
|---|---|---|
| Order | The workflow, `place_order` | Stop, order record, Rulegate, spending and order-rate breakers |
| Expedite | The workflow, `expedite_order` | Stop, manager's answer, lookup at the supplier, Rulegate |
| Answer or signature | `POST /api/asks/{id}/answer`, from the console or the inbox | Key and role, options on the card, card not replaced |
| Stop, Resume | `POST /api/stop` and `/api/resume`, `python -m lookagain.safety`, the file `runs/STOP`; breakers press Stop only | Key |
| Start a run, pull the plug | `POST /api/live` and `/api/live/plug`, on the console's own computer only | Options, services up, no other live run |
| Delete a run | `python -m lookagain.forget <run> --apply`; the harness, before it makes a run again | The run is not going |

### 3.2 What each action does when it is repeated

| External action | Risk on retry | What Look Again does |
|---|---|---|
| Send an order | Ordered twice: the supplier has no idempotency key | Writes "begun" first. On a rerun it looks the order up by PO and reference, and never sends one that is "processing" |
| Send an order after the price or stock moved | A price or backorder nobody approved | Sends the highest approved price, and whether a backorder is allowed, with the order. The supplier refuses it (409) if either moved, and the line goes back to the manager |
| Read an offer | Old data used again | Read again only where an approved decision depends on it |
| Ask a person | Asked twice, or the answer lost | One card per question. The answer is an event in the workflow's history |
| Read acknowledgements | Counted twice; a price nobody checks | Keyed by order id, in any order. Each price is compared with the approval; one that is higher or not confirmed goes to a person |
| Order without an answer | Sent again while the first is still on its way | Looked up 4 times: at once, then after 1, 2 and 4 times the timeout. What follows when it is not there is said below |
| Supplier down (503) or not reachable | The run fails | It took nothing, so it is tried again after `Retry-After` or a growing wait |
| Another 5xx, or the connection breaks after an order or an expedite was sent | Ordered or paid twice | It may have landed: looked up, never sent again blindly. A read is simply tried again |
| Too little time left to hear the answer | An order nobody knows about | An order or an expedite is then not sent; the trace says `not_sent` |
| Too many calls (429) | Hammering the supplier | Waits as long as it says, until the call's time is used up |
| Model call fails | The run stops | Asked once more after 2 seconds, only for a timeout, 408 or 5xx; after a 429 up to four times, with longer and longer waits. A timeout too, because a model call changes nothing. Any other refusal goes straight to the stand-in, marked in the trace. The second reading of an acknowledgement has none: the line goes to the manager |
| Model answer fails its check | A bad answer used | Asked once more, with one line saying what was wrong; the matcher asks again only for the bad lines. Then the stand-in answers, marked in the trace; for the second reading of an acknowledgement the manager does |
| Answer while the worker is down | The answer is lost | It is refused (503) and the inbox says so; the question stays open in Relate. The person answers again after the restart |

**An order nobody can confirm.** A late request could still land after the last lookup. So after a timeout Look Again does not send the order again by itself. The manager gets one card for that line: *Did the supplier get the order for line N?* The answers are "the supplier has it, send nothing" and "it does not, look once more, then send". Only that line waits (its own child workflow, `confirm_order`).

After "send" the order is looked up once more, and the approval, the budget and Stop are checked again. A resend without an answer asks again, up to three times. An expedite without an answer gets the same card. After a kill nobody is asked: when the four lookups find nothing, the order goes out again, and a request that lands even later would make two. Every state is worked out in [the order's life cycle](design/order-life-cycle.md).

**The other three ways** ask nobody. Re-approving the whole PO looks the order up, then sends it again by itself, at most twice; when the third send gets no answer either, the run fails. Restarting and plain resume check nothing: they repeat a request that timed out up to three times before their first lookup, and the run fails when that finds nothing.

Real order standards point the same way: a cXML guide tells suppliers to find duplicates by `orderID` ([source](background.md#5-sources)).

### 3.3 Outer limits

Seconds are before the demo's shortening; `LA_TIME_SCALE` divides supplier waits by 10 and `LA_HUMAN_SCALE` people's waits by 360.

| What | Limit | At most |
|---|---|---|
| One HTTP request to the supplier | 3 s | 3 s |
| One supplier call with all its tries: 3 after a timeout, 20 while it is down, waits up to 30 s each | 600 s in all, without the time Stop held it | 600 s, and never past the end of the run |
| A read before the approval, tried again by Dapr | 3 times, 1 s doubling to 8 s between | three calls |
| A lookup after an order without an answer | 4 lookups, 3 more while it is "processing" | each inside its own 600 s |
| One model request | 120 s; 180 s through Nasiko's router | 180 s |
| One model job | Two requests for a failure or a bad answer, 4 jobs side by side | about 6 minutes |
| A question to a person | Reminder at 2 h, deputy at 4 h, end at 8 h | 8 h |
| An approval | 72 h | 72 h |
| A run in which nothing moves | 300 s, then `STALLED` | 300 s |
| A run held by Stop | 900 s (`LA_HELD_LIMIT_S`) | 900 s |
| A whole run | 2,400 s (`LA_RUN_TIMEOUT_S`), without the time it was held | 3,300 s |

`run_clock.py` gives every call no more time than its run has left. The last three limits belong to the test harness: `test_a_run_in_which_nothing_moves_ends_as_stalled` and `test_a_run_held_past_its_limit_is_ended_and_leaves_the_next_one_free` check them.

## 4. Services and permissions

[services-and-data.md](services-and-data.md) says what each service does, what it sees, how long it keeps it and who may do what.

## 5. Decisions

Why the supplier is simulated, what the four ways mean, how a needless re-run and overspend are counted, and the other choices: [docs/adr/](adr/README.md).

**Changes to the rules.** The last entry is the one that counts. Exact dates were not kept; all are before the runs of 2026-12-09.

| Order | Rule | Before | After | Why |
|---|---|---|---|---|
| 1 | 7 | No window | Parts needed within 4 weeks | Added after blind-10: the policy did not say how to weigh price against lead time |
| 2 | 7 | 4 weeks | **3 weeks** | At 4 weeks, near ties that the labellers had decided by lead time were still open |

The exam results behind them are in [exams/README.md](../exams/README.md). The rules now in force are [policy/purchasing.md](../policy/purchasing.md).

## 6. Known limit: the local Dapr sidecar

On a local `daprd` (seen on 1.17.0 and 1.17.21; how many tries stuck was not recorded, so this says nothing about how often it happens), killing the only worker while it has many activities in flight (for example during the parallel offer reads, `--kill read:138`) can leave the sidecar stuck:

- When the last work-item stream closes, `daprd` unregisters the workflow actors while holding a lock.
- That unregister waits for the in-flight calls to drain. That never happens, because their worker is gone.
- The new worker's stream then waits for the same lock, so it never receives work.
- `daprd` still answers its health check. So a new worker asks whether it is listed; if not, it ends and says so.
- Only restarting `daprd` clears it: `scripts/stack.sh restart-dapr`, then start the worker again. In the case we saw, the run went on from its last step. `down` would lose a waiting run, because Redis keeps the runs in memory only (cause: Dapr v1.17.21, `pkg/runtime/wfengine/wfengine.go:121-131`, the disconnect callback, against the lock at line 111).

Kills right after an order goes out have no calls in flight and are not affected.

On Diagrid Catalyst the same kill recovers: the same instance finishes with 0 duplicate orders. The [break-it results](results.md#trying-to-break-it), this case included, ran on Catalyst (`runs/break_it.json`). Locally, the harness ends such a run as `STALLED` (§3.3) instead of hanging.

## 7. Stopping it, and checking it afterwards

A buyer that can spend money needs a way to stop it at once, limits it cannot cross on its own, and a record nobody can quietly change. Each part below says why it is there.

### 7.1 One Stop for everything (`lookagain/safety.py`)

**Why:** after a crash the question is "did it buy twice?"; before a crash the question is "can I make it stop buying now?". One switch answers it whoever pulls it.

On Diagrid Catalyst the switch is a key (`look-again-stop`) in the project's Diagrid key-value store (`kvstore`, through Dapr's state API). Every worker reads it once a second, so a Stop pressed on one machine holds the workers on every other. A test pressed Stop in one process and a second process saw it 2 s later.

In the recorded runs the quota was used up (section 1.1), so the file switch held Stop. A worker refused by the quota reads the key once a minute instead of once a second.

While a worker on Catalyst has had no good read of the key for `LA_STOP_STALE_S` (5 s), it cannot know whether Stop was pressed on another machine, so its orders and expedites wait (model calls do not); the live page shows **STOP NOT IN SYNC** with the reason. `LA_STOP_STALE_S=0` turns this off and leaves the file switch alone in charge, as on a local sidecar.

The file `runs/STOP` mirrors the switch on each machine. On a local sidecar the file alone is the switch.

While it is on:

- Every order and every model call of a Look Again run waits where it is. The run carries on, in the same workflow instance, after Resume. A step that ends just as Stop pauses the run is not started a second time ([C20](cracks.md#c20)). A Resume that finds nothing paused does nothing, however many arrive ([C21](cracks.md#c21)).
- The harness does not count time under Stop as a stall.
- No run of any of the four ways starts. (The three other ways are measured as they are, so they are not held mid-run.)

The same switch is set by the Stop button on the live run page and the phone inbox (`POST /api/stop`), by `python -m lookagain.safety stop`, by `touch runs/STOP` and by the breakers below. Resume is always a person's act (`python -m lookagain.safety resume` or the Resume button). Each wait is a `held` and a `released` span in the trace.

Breakers, checked before the call that would cross them (Look Again's runs only, so the three other ways are measured as they are):

| Breaker | Trips when | Default |
|---|---|---|
| `outside_approval` | Rulegate blocked an order (rule 5): another supplier, more pieces or a higher price than approved, or a line whose approval says skip | always |
| `spend` | money ordered on the PO would pass the money approved for it | always |
| `order_rate` | more orders in 60 s than `LA_MAX_ORDERS_PER_MINUTE` | 200 (Look Again's recorded runs stay under 80 in any 60 s; ways 1 and 2, which have no breaker, reach 81 and 155) |
| `supplier_errors` | `LA_MAX_SUPPLIER_ERRORS` supplier calls in a row failed after their retries | 3 |
| `tokens` | the run's model tokens would pass `LA_MAX_TOKENS_PER_RUN`, the run's token budget | 300,000 (§7.7) |
| `daily_tokens` | the tokens of all runs in one UTC day would pass `LA_MAX_TOKENS_PER_DAY` | 3,000,000 |
| `model_quota` | the model account is empty, or the Claude subscription's limit is reached; the question is asked again after Resume | always |

A trip writes `runs/<run>/stop-<time>-<breaker>.json` (what, why, which line) and a `kill_switch` span. An order outside every approval is never sent, Resume or not; the line is reported instead.

### 7.2 Approvals that say exactly what they allow, checked by Rulegate

**Why:** "the manager approved line 131" is too loose to check a send against. An approval names the supplier, the pieces and the highest unit price, and it runs out; Rulegate decides each send against it (§1.4).

Each receipt in Relate carries two things:

- `limits`: supplier, quantity, highest unit price. There is one entry per supplier when the manager chose a split.
- `expires`: 72 hours after the approval (`LA_GRANT_TTL_S`), scaled like the manager's timers: 12 minutes at the default `LA_HUMAN_SCALE` of 360.

How they are used:

- An order outside the limits is `order.outside`, which rule 5 blocks.
- A price read past the limits before ordering is a change (`offer.price_up`), not an order outside them. The line goes back to the manager, who sets new limits.
- An expired approval is not a refusal. It is recorded as `approval.expired`, which makes the approval stale for that line. Rulegate's do first `approve` then sends the line back to the manager through the same card flow.
- Expiry is checked again after a breaker has held an order, so an order held past its approval is not sent on the old one.

### 7.3 A trace that shows any edit (`lookagain/trace.py`)

**Why:** every number here comes from the trace, so it must show if someone changed it.

Every record in `trace.jsonl` carries `prev_hash` and `hash` (SHA-256 of the record without its hash), the time, the instance, the worker boot, and the line it is about. Its `kind` is one of these:

| Kind | One record for |
|---|---|
| `step`, `kept` | A workflow step that ran, or was replayed from history |
| `tool`, `retry` | A call to the supplier, or a wait before the next try |
| `relate` | A query to Relate |
| `rules` | An event told to Rulegate, or a decision asked of it |
| `model`, `model_request` | A model job, and each request it made |
| `repair` | A half-written record completed |
| `crash`, `pause` | The planned kill, or the pause of a run without one |
| `safety` | Stop, Resume, a breaker, a held or released step |
| `version` | Which workflow path an instance took |

- Editing, removing, reordering or adding a line breaks the chain.
- Before a run starts, the harness ends every instance of that run still open from an earlier attempt, and marks the instances of the new attempt (`live-<instance>` files). If an earlier attempt's instance still writes a record, the record is kept and marked `stale`, and the run fails (`stale_instances`).
- The run's `result.json` keeps the number of records and the last hash, so a cut-off end shows too.
- A line cut short because the worker was killed while writing it is reported as cut, not as an edit. The next boot starts a new line and chains on from the last whole record.

The chain has no key, so on its own it does not show a rewrite of both files by someone who can write to them. Nasiko's copy does:

- Each record goes to Nasiko as it is written, and again after the run, with the first 16 characters of its hash as the span id.
- `python -m lookagain.replay <run> --nasiko` compares the file with that copy.
- A record edited or added here is missing from Nasiko. A record removed here is still in Nasiko. This holds however the chain was rewritten.

Every run in the packed records and the main runs is compared this way in CI (§7.4); a copy with one order removed and the chain written again is caught (judge-4).

### 7.4 Checking a run from its trace alone (`lookagain/replay.py`)

**Why:** the scoreboard says nothing went wrong; the replay check lets anyone confirm it without trusting the code that ran, the supplier or the model.

`python -m lookagain.replay <run>` needs only `trace.jsonl`. It checks the hash chain first. Then it gives a new, in-memory Rulegate the same purchasing rules and every recorded event in order, and has it make every decision of the run again. Each must come out the same.

It also:

- works each recorded change out again from the numbers that were read, so a change left out of the history shows too;
- checks that every line Rulegate allowed was ordered, every send was allowed first and every line sent back went to the manager;
- checks every send against its approval;
- finds any line sent twice without a lookup that found nothing;
- finds any model batch run twice.

The harness stores the result in each run's `result.json` as `replay_check`. CI runs it on the main run, `s0-l9`, and every packed break_it and recovery-1 run (with Nasiko's saved span list), and expects exactly r1-23 and r1-33 to fail.

What it cannot see on its own:

- The trace and `result.json` are written by the same code. Someone who rewrites both, the chain included, is caught only by Nasiko's copy (`--nasiko`). `--nasiko-saved` repeats that comparison offline against the span list kept beside the trace; it shows records that went wrong after the span list was saved, but someone who can rewrite the trace can rewrite that file too, so it is not independent proof.
- If every Rulegate record is removed and the chain rewritten, the check falls back to its plain-rule path; if one lookup step is removed, the send after it is still allowed by Rulegate's own answer. In both cases only Nasiko's copy shows the removal.
- The supplier's order book and Rulegate's red lines are checked by `scripts/break_it.py` against the running supplier and Relate. The packed records keep each run's supplier rows (`supplier.json`) for checking by hand, and judge-4 needs Relate running for them (Nasiko is read from the kept span lists). Its `results.json` keeps, for each copy, the planted break, whether the verdict was right and which checks failed it; the broken copies themselves are not kept.

### 7.5 Answering on a phone

**Why:** the manager is rarely at the console when line 131 needs a decision.

Start the console with `LA_WEB_HOST=0.0.0.0 python -m lookagain.web`, then open the live run page on the same computer. It shows one link for the manager and one for the director, `/inbox?k=<key>`, each with its own random key made new at each start. The page shows each open question as one card with one button per option and the time to answer by, and Stop at the top. It asks for news every 2 seconds, and every 4 while nothing changes.

What the console accepts:

- **From another machine** a request needs the key, in the link or the `x-inbox-key` header. Without it, or with a wrong one, the answer is 401. The page keeps the key for its tab and takes it out of the address bar.
- **An answer is given once.** When the run has it but Relate could not record it, pressing again does not send it twice.
- **Two keys.** The manager's key cannot sign for the director (403).
- **The inbox only.** The key opens the open questions, an answer, Stop and Resume. Starting a run, pulling the plug and the recorded data stay on the console's own computer (403).
- **This computer is trusted.** A request from the machine itself needs no key ([who can reach what](../LOCAL_DEV.md#who-can-reach-what)).
- **Plain HTTP** unless `LA_WEB_CERT` and `LA_WEB_CERT_KEY` name a certificate, so use it on a network you trust.
- The console answers only to its own address in the Host header, and takes a POST only as JSON. So a web page on another site cannot read it or press Stop, Resume or an answer.
- An answer must be one of the options code wrote on the card. An approval is only yes or no.
- Size and rate limits: [services-and-data.md](services-and-data.md#limits).

On the live run page, tick "I answer as the manager on my phone" before starting a live run, and the simulated manager leaves the cards to you.

### 7.6 Testing the model on cases it has not seen (`exams/`)

**Why:** a fixed test list the model was tuned on proves little. Each exam set is new and run once. The newest scores are in [results.md](results.md#the-model-on-cases-it-has-not-seen), how sets are made in [exams/README.md](../exams/README.md), how they are labelled in [exams/LABELLING.md](../exams/LABELLING.md).

### 7.7 Tokens: counted per action, kept low

Every model call is counted twice:

- by Nasiko's LLM router, which records each call's tokens and cost under the agent that made it;
- in the run's own trace, from the model's usage block.

`result.json` has a `tokens` block made from the trace (`lookagain.trace.token_use`). For each action (pick offers, read an acknowledgement, write a card) it gives the calls, input and output tokens, the lines it covered and the tokens per line. It also gives the run's total against its budget. The demo's Nasiko tile shows the total against the budget.

The budget is the `tokens` breaker above. The model is not called again once a run has used 300,000 tokens, and the run waits on the Stop switch. A budget of 80,000 was tried first. It tripped in a break_it case where many lines went back to the manager, each with its own card (84,000 tokens). So it went back to 300,000: far above a normal run, low enough to stop a loop.

Diagrid has token budgets of its own, but they count only requests made through Dapr's conversation API, where Catalyst calls the model. Here the model is called through Nasiko's router by the CrewAI agents, so Nasiko counts the tokens and the breaker enforces the budget.

**Coverage.** All 12 model calls of the Look Again run have a token count and a price. What they cost: [results.md](results.md#time-and-cost).

The run used 33,294 tokens (CrewAI's own count agrees): 26,032 to pick offers for 161 lines in 9 calls (162 per line) and 7,262 for three cards. Three cuts, measured on one batch of 20 lines (three calls each):

- The answer's shape is sent with one sample line instead of all twenty, in compact JSON.
- The lines are sent in compact JSON, without the part number, which the matcher does not need.
- The reason is held to ten words.

Input fell from 1,987 to 964 tokens a batch. Output, most of it the model's own reasoning, varied from 2,100 to 3,200 tokens on the same batch before and after, so the cuts are counted on input only. fal's endpoint requires reasoning on; asking for low effort changed nothing measurable. Run again on the cut prompts, the exam sets blind-11 to blind-13 scored 95 % or more on every item but one: blind-11's red-team prices stayed at 17/18, as before the cuts (b11-rt-05, a price in an attachment). blind-13 scored as it did before the cuts.

## 8. From approval to the first bike

A real purchase does not end when the last order goes out. What the manager signs needs to show why each supplier was chosen; who may sign depends on the amount; and the plant cares about one date, the week it can start building. Each of these is one more piece of the same durable workflow.

### 8.1 The approval package (`approval_package` in `lookagain/activities_approve.py`)

Before the manager is asked, one activity builds what they approve on. For every line: the offer chosen under rule 7, the pieces to order there, the offers it was compared with and what each would cost more in all, the line matcher's reason, and whether the part has only one approved supplier. For each supplier: its delivery record, kept in Relate from every PO the tracker followed (8.3) on top of a seeded history that stands for the plant's records before Look Again (simulated). The package is saved in Relate under the hash of its contents, and every approval of the PO names that hash.

Where a supplier's minimum order is above the need, the signature names the line, both quantities and the extra money, and the approval is for the larger quantity. Nothing is ordered beyond it (rule 5).

The package is an activity result, so it is in the instance's history. A worker that dies while the manager reads it comes back to the same package, not one rebuilt from offers read again.

### 8.2 Who signs (rule 8)

[`policy/purchasing.md`](../policy/purchasing.md) line 12: the purchasing manager approves the PO and each line's answer; a PO above USD 5,000, and a line's answer that costs more than USD 2,000 above its approval, need the operations director too. A question nobody has answered 4 hours after it was asked goes to the approver's deputy, who has the same authority.

- **Timers.** Each question waits on its answer raced against three durable timers: a reminder at 2 hours, the deputy at 4, expiry at 8 (shrunk in a run like every human wait). They survive a crash like any other step: a worker that comes back finds the timers still running.
- **Who answered.** The answer carries the role the question was waiting for, set by the inbox from the question, never by the page. The approval records everyone who signed.
- **On the phone.** The inbox shows a signature as one card: the order or the line, the package's counts (lines, lines with offers compared, lines with one supplier) and each supplier's on-time record, with Sign and Do not sign. A question that went to a deputy says so at the top. A late part shows when it arrives against the start week, with the two options code wrote.
- **Checked by Rulegate.** An approval whose signers do not cover it makes every order under it `order.unauthorized`, which the rule `approver-has-authority` forbids. The replay check works the authority out again from the signers in the trace, so an approval rewritten to say "ok" is still caught.

### 8.3 Until the build can start (rule 9; `clear_to_build` and `replan_line` in `lookagain/workflow_build.py`)

Production starts 3 weeks after the order (rule 7's window). After the last order, a child workflow follows the PO's deliveries:

- **Once a week** (a durable timer; one supplier week is `LA_WEEK_S` seconds in a run, 30 by default, so a card the model writes is answered within one week), one activity asks the supplier where every order is: pieces received, the week the rest arrive. The answer goes into Relate, where it becomes each supplier's delivery record for the next approval package.
- **A part that will arrive after the start** becomes its own child workflow: the card writer words one card with two options code wrote, pay to expedite (the supplier's fee, 12 % of the unit price for each piece still to come) or start production later. A part is late when pieces the build needs are late; pieces to spare from a minimum order do not count. An expedite above USD 2,000 needs the director's signature too (rule 8).
- **The expedite is paid once.** Rulegate allows it only after the manager's answer for that line (`expedite-after-answer`). The supplier charges every request, so the activity writes "sending" before it asks, looks the order up first, and after a request with no answer looks again (1, 2 and 4 times the client timeout) before it asks again. A worker that dies mid-request leaves the "sending" record, so the next one looks before it asks. An expedite that our record says is paid but the supplier's page does not show is never paid on that ground: it is looked up again, then the manager is asked.
- **Continue-as-new each week.** The tracker starts each week as a fresh instance with the same id, carrying only what it decided. Its history stays one week long however long the parts take.
- **Clear to build** only when every one of the 161 BOM lines has all its pieces in. A line never ordered, skipped, or ordered short keeps it waiting, and an empty PO is never clear. The tracker returns the week the last piece arrived, the start week (later if the manager chose to start later), and how many bikes the parts allow.

In the recorded runs, the supplier announces a week after the order that two shipments slip by 3 weeks: the suspension forks (line 2) and the cable end crimps (line 44). Both would arrive after the start.
