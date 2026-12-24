# Interfaces

Three small web services, all in FastAPI. The bodies and answers are written once, in `lookagain/schemas.py`; the tests compare the routes and error codes below with the code. None of them is meant for the open internet.

An unknown field in a body is refused. The converter speaks the OpenAI format instead, so it lets unknown fields pass.

## The console

`lookagain/web.py`, on `127.0.0.1:8700`. An error is `{"detail": "a sentence for a person", "code": "A_FIXED_WORD"}`.

**Who may call.** `lookagain/web_guard.py` decides before any route runs:

- *This computer* needs no key. The address in the request must be one the console knows.
- *Another machine* needs an inbox key, as `x-inbox-key` or `?k=`. The manager and the director have different ones; each answers only its own questions. It reaches the routes marked **phone**, nothing else.
- *Anyone* gets the page code without data: `/inbox`, `/health`, `/static/...`, `/demo/shared/...` and the icon.

| Route | Does | Body or query | Answer |
|---|---|---|---|
| `GET /` | The live console page | | page |
| `GET /inbox` | The inbox page, for a phone too | | page |
| `GET /health` | Is it up, which commit | | `Health` |
| `GET /api/inbox/link` | The phone addresses, one per role | | `InboxLinks` |
| `GET /api/inbox` | **phone** Open questions of this key's role, and Stop | | `InboxOut` |
| `GET /api/asks` | Open questions as stored | `po` | list |
| `POST /api/asks/{ask_id}/answer` | **phone** Answers one question | `AnswerIn`: `option` or `approve`, `revision`, `shown_at` | `Ok` |
| `GET /api/asks/{ask_id}/lines` | **phone** Every line a signature is about; when the whole order is approved again, the lines that did not change | | `PackageLines` |
| `GET /api/asks/history/{run}` | Questions and answers of a run | | list |
| `GET /api/safety` | **phone** Is Stop on, and why | | object |
| `POST /api/stop` | **phone** Presses Stop | `StopIn`: `source`, `reason` | `StopState` |
| `POST /api/resume` | **phone** Lets orders go out again | | `ResumeOut` |
| `GET /api/live` | The live run: state, counters, commit | | object |
| `POST /api/live` | Starts a live run; answers 202 at once | `LiveIn`: `mode`, `manager_delay`, `break_at_123`, `phone`, `operation_id` | `LiveOut` |
| `POST /api/live/plug` | Kills the live run's worker | `PlugIn`: `when` (`next_send` or `now`), `run` | `PlugOut` |
| `GET /api/runs` | Finished runs on this machine | | list |
| `GET /api/scoreboard` | The four ways side by side | | object |
| `GET /api/trace/{run}` | A run's trace | | object |
| `GET /api/board/{run}` | The 161 lines and their state | | object |
| `GET /api/repairs/{run}` | What was looked up and set right | | object |
| `GET /api/brief/{run}` | What was known when a new worker started | | object |
| `GET /api/audit/{run}` | Orders against approvals | | object |
| `GET /api/why/{run}/{line}` | Why a line was ordered as it was, from Relate | `via` (`bolt` or `mcp`) | object |
| `GET /api/search/{run}` | Finds lines by words | `q` | object |

`/static` and `/demo` serve files.

**Asking twice.** `POST /api/live` with an `operation_id` that was used before gives the same run back. An answer to a question that is closed gets 409 `ASK_CLOSED`; one to a card that changed meanwhile gets 409 `QUESTION_CHANGED`. Stop pressed twice stays Stop.

**Limits.** 64 KB per body. In one minute 10 wrong keys, 30 presses of Stop or Resume and 60 answers; then 429 with `Retry-After`. Counted in the process, so a restart begins at zero.

| Status | Code | Means |
|---|---|---|
| 400 | `BAD_REQUEST`, `BAD_SEARCH`, `NOT_ON_THE_CARD`, `YES_OR_NO` | Cannot be used: an empty search, an option the card does not have, a signature without yes or no |
| 401 | `INBOX_KEY` | No key, or a wrong one |
| 403 | `WRONG_ADDRESS`, `NOT_JSON`, `NOT_ALLOWED`, `WRONG_ROLE` | Another host name, a form instead of JSON, not reachable from outside, somebody else's question |
| 404 | `NOT_FOUND`, `NO_OPEN_QUESTION`, `NO_PACKAGE`, `NO_SUCH_RUN`, `NOT_A_WHOLE_RUN`, `NOT_ON_SCOREBOARD`, `NO_SCOREBOARD` | Not there |
| 405 | `WRONG_METHOD` | |
| 409 | `CONFLICT`, `ASK_CLOSED`, `QUESTION_CHANGED`, `RUN_GOING`, `NO_LIVE_RUN`, `RUN_CHANGED`, `WORKER_STARTING` | The state has moved on; read again |
| 413 | `TOO_LARGE` | |
| 422 | `BAD_FIELD` | A field is missing, unknown or out of range; the sentence names it |
| 429 | `TOO_MANY_REQUESTS` | |
| 500 | `INTERNAL` | A fault here; the log has it |
| 503 | `SERVICE_OFFLINE`, `RELATE_OFFLINE`, `ENGINE_OFFLINE` | A service it needs is off; the sentence says what to start |

## The simulated supplier

`lookagain/distributor.py`, on `127.0.0.1:8701`. No key: it is a stand-in for this machine only. The buyer's routes need the header `X-World`, which names the run's own copy. Routes under `/admin` set up and read that copy; the buyer never calls them.

| Route | Does | Body or query | Answer |
|---|---|---|---|
| `GET /health` | Is it up | | `Health` |
| `GET /products/{mpn}` | An offer: price, stock, lead time, packaging, minimum order | `dist`, `line` | object |
| `POST /orders` | **Places an order.** Sent twice, it is two orders | `OrderIn` | `OrderOut`; `order_id` -1 means "being processed" |
| `GET /orders` | Looks orders up | `po`, `line`, `dist` | list |
| `GET /acks` | Its confirmations | `po` | list |
| `POST /acks/publish` | Sends the confirmations as messages | `po`, `nonce` | `PublishOut` |
| `GET /deliveries` | When parts arrive | `po` | list |
| `POST /orders/{order_id}/expedite` | **Charges a fee** for faster delivery, on every call | `ExpediteIn` | `ExpediteOut` |
| `POST /admin/world` | Makes a copy, with the faults it should have | `WorldIn` | `WorldOut` |
| `DELETE /admin/world/{world}` | Removes a copy | | `Ok` |
| `POST /admin/change` | Changes offers or faults in the middle of a run | `ChangeIn` | `Ok` |
| `GET /admin/orders` | The order book, as the scorer reads it | `world` | list |
| `GET /admin/calls` | Every call it got | `world` | list |
| `GET /admin/offer` | One offer, without counting as a call | `world`, `mpn`, `dist` | object |

`max_unit_price` and `backorder_ok` in an order are conditions: if they no longer hold, nothing is ordered.

| Status | Code | Means |
|---|---|---|
| 400 | `NO_WORLD` | The header is missing |
| 404 | `NO_SUCH_WORLD`, `NOT_STOCKED`, `NO_SUCH_ORDER` | |
| 409 | `CONDITIONS_CHANGED` | Dearer, or short of stock; gives the price and stock now |
| 429 | `RATE_LIMIT` | More than 120 calls a minute; wait `Retry-After` |
| 503 | `SUPPLIER_DOWN` | Off for a while |
| 504 | `REQUEST_LOST` | A test case: the request never arrived |

## The converter

`lookagain/fal_openai.py`, on `127.0.0.1:8790`. Nasiko's router speaks the OpenAI format; this passes its calls on to fal.ai, or, when `LA_MODEL` is a `claude-*` model, to the signed-in `claude` program. Every call costs money or uses up the subscription. It wants `Authorization: Bearer` with the secret in `runs/secrets/`, and answers errors in the OpenAI form `{"error": {"message", "type", "code"}}`.

| Route | Does | Body or query | Answer |
|---|---|---|---|
| `GET /health` | Is it up; no secret needed | | object |
| `GET /v1/models` | The one model it passes on | | list |
| `POST /v1/chat/completions` | One answer of the model, also as a stream | `ChatIn` | OpenAI form |

| Status | Code | Means |
|---|---|---|
| 401 | `BEARER_SECRET` | |
| 402 | `OUT_OF_QUOTA` | The account at fal.ai is empty, or the Claude subscription's limit is reached |
| 404 | `OTHER_MODEL` | It passes one model on, not this one |
| 422 | `BAD_FIELD` | |
| 429 | `TOO_MANY_REQUESTS`, `UPSTREAM_429` | `LA_FAL_OPENAI_PER_MINUTE` reached; or the Claude program was asked too often |
| 502 | `UPSTREAM_FAILED`, `UPSTREAM_<status>` | The model service answered with a fault |
| 503 | `NO_FAL_KEY`, `NO_CLAUDE_PROGRAM`, `NOT_SIGNED_IN` | The way to the model is not set up |
| 504 | `UPSTREAM_TIMEOUT` | |
