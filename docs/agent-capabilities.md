# What the agents can do

Four CrewAI agents (`lookagain/crew.py`) do the model's work. Everything not named here they cannot do: there is no tool for ordering, approving, writing, sending a message, or reaching the web.

| Agent | Does | May use | Its answer is used after |
|---|---|---|---|
| Line matcher | Names an offer per line and words the reason; code picks the offer that is ordered (rule 7) | nothing | each line once, a supplier that has the part, a reason with no new number |
| Acknowledgement reader | Reads the price in a supplier's note | `search_memory` | the price follows from the note's own numbers, or from words quoted out of the note |
| Status reader | Says in one of five values what a supplier's status text means | nothing | the words it rests on stand in the text, and so does the date |
| Question reader | Says what each question and each other amount in a supplier's note is about, out of a closed list | nothing | every word it quotes stands in the note; every question and other price that code sees is accounted for |
| Card writer | Words a card for the manager | `search_memory` | the options are code's, and no new number |

`search_memory` finds lines of this run's parts list in Relate by words and vectors, at most 5 a time. It goes through Relate's own server for tools with a login that can only read. That server has two tools, `read_cypher` and `get_schema`; the agent gets only the search built on the first.

A card also gets the last 3 readings of the line's offer. If they cannot be read, the model is told so. The agents keep nothing between calls: CrewAI's memory, planning and tracing are off, and an agent takes at most 3 steps.

- **When they work:** only when a step of the workflow asks. An agent has no schedule and no reminders; the workflow has the timers.
- **What must be set:** a model and its key or route ([settings](run-it.md#settings)). Without them a stand-in with fixed rules answers. The search also needs Relate running.
- **What the evidence does not show:** only blind-20 ran on the present words of the four older agents, and only blind-22, with acknowledgements alone, on the question reader; the attacks on its cards never reached the card writer, so they say nothing about how that agent resists one, while the status reader met 33 of them and 17 planted texts more; the older sets measured earlier words; the suppliers' notes in the exams and the runs are made up, and no person has checked the labels.

## Limits

| Limit | Value | Where | When it is reached |
|---|---|---|---|
| Lines in one question | 20 | `MATCH_BATCH` | the next question |
| Questions at once | 4 | `MODEL_PARALLEL` | they wait |
| Answer, thinking included | 8000 tokens | `MAX_ANSWER_TOKENS` | refused as `cut_off` |
| Supplier's note | 6000 characters | `MAX_NOTE_CHARS` | not sent; a person reads it |
| Tries after a failed or refused answer | 1 | `LA_MODEL_RETRIES` | the plain rule answers |
| Tokens in one run | 300000 | `LA_MAX_TOKENS_PER_RUN` | Stop |
| Tokens in one day, all runs | 3000000 | `LA_MAX_TOKENS_PER_DAY` | Stop |

A failed call waits 2 seconds before the second try. It is repeated only when that can help: no answer in time, or a fault on the other side. After "too many calls" the question goes out again up to four times, over about two minutes, before the plain rule answers. A wrong key or an empty account is not tried again.

Around the agents, code has limits of its own: orders per minute (`LA_MAX_ORDERS_PER_MINUTE`, 200), supplier errors in a row (`LA_MAX_SUPPLIER_ERRORS`, 3), signatures above USD 5,000 and a line's extra cost above USD 2,000 that need the director. They are in [how it works](how-it-works.md) 7.1 and [the purchasing rules](../policy/purchasing.md).

## Fit the task to the tool

- A comparison, a sum, a limit, a lookup: code. The model gets what needs reading or wording.
- Everything an agent needs is in its task; the search is for what cannot be known beforehand.
- A new tool that reads: a login that can only read, a limit on what comes back, a test of what it does when it is empty and when it is down.
- A new tool that writes does not go to an agent. The agent may propose; Rulegate and a person decide, and code does it.
