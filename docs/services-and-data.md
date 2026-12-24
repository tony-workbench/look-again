# Services, data and limits

What each outside service does, what it sees, how long it keeps it, and the limits the code sets. Set-up is in [run-it.md](run-it.md).

## Services

| Service | Used for | Login | Scope | State |
|---|---|---|---|---|
| Diagrid Catalyst | The durable workflow; pub/sub and the key-value store while the plan's quota lasts | `diagrid login` | Read and write in project `look-again` | Used in the recorded runs |
| Relate | The run's memory | Generated, `runs/secrets/relate.auth`; its MCP server has a read-only login of its own | Read and write on this machine; the model reads only | Used in the recorded runs and in CI |
| Rulegate | Decides every order | None, runs inside the worker | The run's own store | Used in the recorded runs and in CI |
| CrewAI | Runs the model's jobs as agents | None; telemetry is off | No access of its own | Used in the recorded runs |
| Nasiko | Traces, model router, MCP gateway | Generated, `runs/secrets/nasiko-user.auth`; `nasiko.auth` for setup only | An ordinary user, `look-again`; the admin only during setup | Used in the recorded runs; its cloud version is not run |
| fal.ai | Gemini through its OpenRouter endpoint; the bike picture | `FAL_KEY` | Model calls | Used in the recorded runs |
| Gemini API | Gemini directly | `GEMINI_API_KEY` | Model calls | Tested with a local double only |
| Anthropic | `claude-*` models | `ANTHROPIC_API_KEY` | Model calls | Used in the exams made with Claude, at most three calls at once |
| Claude subscription | `claude-*` models through the `claude` program | `claude auth login`; the program keeps it | Model calls without tools | Used in the exams made with Claude |
| ElevenLabs | The film's narration | `ELEVENLABS_API_KEY` | Speech | Used for the film only |

The project's owner holds these accounts and is the person to ask. The state column is from the recorded runs of 2026-12-09 and the checks of 2026-12-22.

**The provider is not the model.** `LA_MODEL` names the model, `LA_MODEL_VIA` the way to it. The route's name does not prove which model answered: the trace keeps the id the endpoint sent back (`answered_by`), and the recorded runs were made before that field existed.

**Registered is not usable.** The agents' search tool is always registered, but it only finds something while Relate runs. In the same way, a card is written first and shown on the phone when the inbox next asks for it.

## What leaves the machine

- **To the model** (fal.ai, Google or Anthropic, whichever is set): the text below. The `claude` program adds the date, the system, its empty working folder's path and the email address of the account that is signed in.
- **To Diagrid Catalyst:** the workflow's inputs, results and history.
- **To Nasiko:** the trace, without prompts or answers. The self-hosted server is on this machine.
- **To ElevenLabs and fal.ai**, only when `scripts/voice.py` or `scripts/layer_parts.py` is run: the narration lines, the bike picture and its prompts.
- **The browser app sends nothing.** Its order stays in the browser until **Start over** clears it.

The model sees:

- part names, quantities and the offers' price, stock and packaging, to pick an offer;
- one line's approval, new offer, options and earlier answers, to word a card;
- a supplier's acknowledgement note with its line number and quantity, to read the price;
- up to five parts of the same order that the search tool found.

Keys never go into a prompt. The only tool is `search_memory`, which reads; code, not the model, sets the order it searches. No agent can order, approve or write a record.

## What each vendor does with it

Read on 2026-12-22 on the pages linked here.

| Vendor | Trains on it | Keeps it |
|---|---|---|
| Google (Gemini API) | [Paid use: no. Unpaid use: yes, and people may read it](https://aistudio.google.com/docs/terms) | [55 days, to detect abuse](https://aistudio.google.com/docs/usage-policies) |
| fal.ai | [No, except for models it lists as excluded](https://fal.ai/legal/api-services) | [90 days by default; the header `X-Fal-Store-IO: 0` turns it off](https://fal.ai/docs/documentation/model-apis/media-expiration) |
| OpenRouter, behind fal.ai | It depends on the provider it calls | [Prompts and answers not by default; metadata yes](https://openrouter.ai/docs/guides/privacy/data-collection) |
| Anthropic | [No](https://www.anthropic.com/legal/commercial-terms) | [30 days; flagged content up to 2 years](https://privacy.claude.com/en/articles/7996866-how-long-do-you-store-my-organization-s-data) |
| Anthropic, by subscription | [Only if the account's privacy setting allows it](https://privacy.claude.com/en/articles/10023548-how-long-do-you-store-my-data) | Up to 5 years if it does; the page names no period for coding sessions otherwise |
| ElevenLabs | [Yes, unless turned off under "Data use"](https://elevenlabs.io/terms-of-use) | [Until deleted; no retention only on enterprise plans](https://elevenlabs.io/docs/developers/resources/zero-retention-mode) |
| Diagrid Catalyst | Not stated on the page read | [API logs with request and response bodies: 3 days on the free plan; metrics 7 days](https://docs.diagrid.io/operate/project-operations/observability/). No switch is described there |

The code does not send fal.ai's no-storage header.

## Where a run's data is

| Place | What | Kept |
|---|---|---|
| `runs/<run>/` | Trace, result, Rulegate store, logs | Until deleted |
| `runs/graph` | Relate: every run's lines, approvals, orders | Until deleted |
| `runs/distributor.db` | The simulated supplier's order book | Until deleted |
| `runs/logs`, `runs/locks`, `runs/model-tokens` | Service logs, order locks, tokens per day | Until deleted |
| Redis (local run) | Dapr's workflow state, in memory only | Until `stack.sh down` |
| Nasiko's Docker volumes | Spans | 31 days (`block_retention: 744h` in the pinned version's `tempo.yaml`) |
| `runs/catalyst-archive`, `runs/catalyst-outbox` | Finished Catalyst histories, writes Catalyst refused | Until deleted |
| Catalyst's key-value store | 360 archived histories | Until deleted |

**Back up** `runs/` (without `runs/secrets/` when the copy leaves this machine), and keep your own keys elsewhere. Stop the stack first, so that the databases are whole.

**Delete a run** with `python -m lookagain.forget <run>`, which lists what it would remove; `--apply` removes the workflow instances, the run's records in Relate and at the simulated supplier, `runs/<run>` and its files in `runs/locks`. It refuses a run that is still going. Copies elsewhere are deleted by the person who holds those accounts:

- Nasiko: its spans end after 31 days; removing its Docker volumes removes them all at once.
- Catalyst histories: `scripts/catalyst.sh python scripts/catalyst_archive.py purge` lists the finished ones it would remove; `--apply` removes them.
- Catalyst's archive: delete the `archive/<instance>` keys in the project's key-value store.
- fal.ai, Google, Anthropic: by their own periods above, or in the account.

## Limits

| Limit | Value |
|---|---|
| Browser app: parts list | 1,000 rows, 1 MB, `.csv`, `.tsv` or `.txt` |
| Browser app: pieces | 100,000 per unit, 100,000 units |
| Console: request body | 64 KB (413 above it) |
| Console: one address, per minute | 10 wrong keys, 30 Stop or Resume, 60 answers (429 above it) |
| Parts per model batch | 20 |
| Model answer | 8,000 tokens, with the model's thinking |
| Model calls at once | 4 |
| Agent steps per task | 3 |
| Model tokens | 300,000 per run, 3,000,000 per UTC day over all runs |
| Orders | 200 a minute |
| Failed supplier calls in a row | 3, then Stop |
| Deliveries followed | 40 weeks |
| Simulated supplier | 120 calls a minute |

The agent sets no longest parts list; 161 lines is the longest it was run with. Times and retries are in [how-it-works.md](how-it-works.md#33-outer-limits).

**How the browser app reads a pasted list.** File type and size come first, then the number of rows, then each row from the top: part number and quantity, then the target price. The first wrong row is named and the whole list is refused, so nothing is ordered from half a list.

## The Catalyst quota, 2026-12-09

The free plan's monthly request quota for pub/sub and the key-value store ran out before the recorded runs. Catalyst answered HTTP 429; workflows were not affected. The number of refused calls was not kept.

What the runs did instead: the buyer asked the supplier for its acknowledgements, a file held Stop, and refused writes were kept for later. The histories were archived and later copied into the key-value store.

| Way out | Cost | Effect |
|---|---|---|
| Upgrade the plan | A paid plan | Pub/sub and the shared Stop switch work at once |
| Wait for the next month | Time | The same, until the quota is used up again |
| Archive and purge | None | Frees workflow storage, not requests |
