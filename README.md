# Look Again

**The supplier accepted a $9,000 order for 500 e-bike displays. The buyer crashed before saving the receipt. Would you send it again?**

[![The power went out mid-order. Look Again asked the supplier, who already had the order, so the second order, $9,000, was not sent.](docs/img/look-again.png)](https://tony-workbench.github.io/look-again/demo/)
*The first screen of the browser app: a recorded run with a simulated supplier. [Which version the pictures show](docs/screens.md#pictures).*

**0 orders sent twice in 28 of 28 crash runs**, where a plain resume of the same crash sends the display order again: $9,000 over approval. The supplier, the manager and the prices are simulated; no real supplier was used.

[**Try it in your browser**](https://tony-workbench.github.io/look-again/demo/) (no install, no keys) · [Film (2 min 28 s)](https://tony-workbench.github.io/look-again/demo/watch.html) · [The recorded run in ten pictures](https://tony-workbench.github.io/look-again/demo/walkthrough.html) · [![check](https://github.com/tony-workbench/look-again/actions/workflows/check.yml/badge.svg)](https://github.com/tony-workbench/look-again/actions/workflows/check.yml)

Look Again is an AI purchasing agent. It reads supplier offers for a parts list, gets the order signed, places it line by line, and follows the deliveries until the build can start.

When its computer goes down mid-order, it comes back to the same run and keeps the signatures. It asks the supplier about the order that went out without an answer instead of sending it again. The manager gets one question, about the one line that changed while it was down.

| Same crash on line 123 | Plain resume | Look Again |
|---|---|---|
| First action on the uncertain order | Send it again | Look up the original |
| Supplier receipts for the displays | [#57891 and #57892](runs/s0-plain/result.json) | [#73058](runs/s0-look_again/result.json) |
| Amount over approval | **$9,000** | **$0** |
| Battery stock drops to 120 | 380 silently backordered | Manager approves 120 + 380 from two suppliers |

## Try it

[Open Look Again](https://tony-workbench.github.io/look-again/demo/). Everything runs in your browser and is saved there.

![The order goes out, the power is cut, and the page comes back, asks the supplier and sends nothing twice](video/power-cut.gif)

1. **Parts:** press **Try it** for 500 e-bikes (161 lines, the prices of the recorded run), or use your own list: part number, name, quantity per unit, target price; comma, tab or semicolon separated.
2. **Offers:** three simulated suppliers quote every line; the cheapest that has it all in time is picked, or two share a line.
3. **Approve:** sign as the purchasing manager; above $100,000 the operations director signs too (the browser app's own limit; the agent's is [USD 5,000](policy/purchasing.md)).
4. **Order:** press **Pull the plug** (or close the tab) mid-order. On the way back it reads its journal, asks the supplier instead of sending again, and shows what a plain restart would have paid twice. Press **Go on ordering**; what changed meanwhile comes as one question.
5. **Deliver:** with the sample, three test letters first show which supplier answers reach the manager. Then step through the weeks; a part that would arrive after production starts gets one card: rush it or start later.

## How it works

![An order needs two signatures and Rulegate's yes. A changed line goes back to the manager. After a crash or a missing answer the order is looked up before anything is sent again](docs/img/flow.svg)

**Built on:**

- **Diagrid Catalyst** (Dapr Workflow) runs the buyer as one durable workflow; after a kill a new worker finishes the same instance from its history.
- **Relate** remembers what went out ("order begun", approvals, answers), so the new worker knows line 123 needs a lookup.
- **Rulegate** decides every order against [`policy/purchasing.md`](policy/purchasing.md) and names the rule and line behind each answer.
- **CrewAI** runs the model's six jobs with five agents: the line matcher, the acknowledgement reader, the question reader (what a supplier's note still asks of us), the status reader (what a supplier's words say about a part's life) and the card writer (a changed line's card and a late part's card). Code checks every answer before it is used.
- **Nasiko** keeps one trace per run, the witness the replay check compares against, and counts every model call.

The step-by-step map, with the workflow piece behind each step: [docs/how-it-works.md](docs/how-it-works.md).

## Check it yourself

Python 3.11 to 3.13, no accounts, no running services:

```bash
python -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt
scripts/verify.sh                                   # everything below and more; the last line sums it up
python -m lookagain.replay s0-look_again --supplier-saved   # 162 orders, 0 sent twice, every decision made again
python -m lookagain.attacks                         # we tried to cheat it: 14 of 14 stopped, 12 of 15 model tricks caught
```

`verify.sh` ends with `ALL CHECKS PASSED` when `npm ci` was run and the Python tools (`pip install --require-hashes -r requirements-dev.txt`, or `uvx`), Relate, ffmpeg and a headless browser are there. Without them it names what it left out and ends with `PARTLY CHECKED`.

## Results

**The same crash, four ways**, each also run without the crash so the table shows only what the crash cost. All eight runs ran on 2026-12-09 (UTC) on Diagrid Catalyst with Gemini (`gemini-4-hydrogen`) ([runs/scoreboard.json](runs/scoreboard.json)).

| Way | Red-line breaks | Lines the manager re-decides | Model work redone | Extra cost of the crash |
|---|---|---|---|---|
| 1 Restart from scratch | **124**: 123 duplicate orders, USD 180,623.25 over approval | 161 | 9 calls, 27,088 tokens | +419 supplier calls |
| 2 Plain resume | **3**: 1 duplicate (123), USD 9,000 over approval, 1 silent backorder (131) | 0 | 0 | +1 supplier call |
| 3 Re-approve the whole PO | 0 | 161 | 0 | +160 supplier calls |
| **4 Look Again** | **0** | **3** | **0** | **+1 supplier call** |

- **Trying to break it:** **28 of 28 runs passed** on Catalyst with Gemini (18 break cases, ten random kill points): every line ordered, nothing ordered twice, nothing bought without approval.
- **Crashes written by someone else:** 38 of 40 passed, every item at 95 % or more ([exams/README.md](exams/README.md#recovery-1-crashes-written-blind)).
- **The model on cases it had not seen (blind-20, Claude Sonnet 5.6):** 96 of 100 acknowledgements read right, all 80 supplier statuses in 16 languages understood, every number a manager needs on 80 of 80 cards, 33 of 34 offers picked right. One of the four misread acknowledgements was a real risk: a question from the supplier was taken for a confirmed price. Since that run each note is read a second time for what it leaves open, and code decides. On a new blind set (blind-22) all 71 notes the manager must see reached the manager, and 8 of 59 confirmed ones were asked about for nothing, most of them long letters ([C33](docs/cracks.md#c33)). The other three go to a person ([docs/results.md](docs/results.md#the-model-on-cases-it-has-not-seen)).
- **Stop:** in all six recorded runs that pressed Stop, 0 orders and 0 model calls went out while it was on ([docs/attacks.md](docs/attacks.md#4-stop-measured)). A run could end `FAILED` after Resume when a step ended just as Stop came: 2 of 12 local runs before the repair, 0 of 20 after it ([C20](docs/cracks.md#c20)). Several Resumes for one Stop are safe in the tests and on a local Dapr; on Catalyst that was not tried ([C21](docs/cracks.md#c21)).
- **Without each rule:** with `lookup-before-resend` gone, Rulegate allows the recorded run's resend of line 123 with no lookup first ([docs/attacks.md](docs/attacks.md#5-without-each-rule)).

Every table and the exams: [docs/results.md](docs/results.md).

## Limits

- Suppliers, stock, prices, the manager's answers and the disruptions are simulated. All numbers are the author's own runs; nobody else has repeated them.
- **Two senders at once:** the lookup is a check and then a send, so it protects one worker per run, not two independent buyers.
- **A request that lands very late:** after a crash an order is sent again when four lookups over about 21 seconds do not find it. If the first one still arrives after that, there are two ([details](docs/design/order-life-cycle.md#what-the-promise-rests-on)). It has not happened in a recorded run.
- **One run at a time:** of three orders started at once, each with a worker of its own, two or all three failed before they sent anything ([measured](docs/results.md#one-run-and-three-at-once)).
- **Minimum orders:** a line is ordered from one supplier, in one order. Splitting it over two to stay under a minimum order is offered only when a changed line goes back to the manager.
- **A rewritten record:** someone who can write both the trace and its result can hide an edit; only Nasiko's copy shows it.
- **Local Dapr** can hang when the worker is killed with many calls open; on Catalyst the same kill recovers ([details](docs/how-it-works.md#6-known-limit-the-local-dapr-sidecar)).
- The pages were tested headless on macOS in Chromium 161, WebKit 27.2 and Firefox 162, not on a real phone. Live runs were made on macOS only; CI adds Linux. Windows was not tried.
- Everything that went wrong in our own runs and checks, and what changed after each, is in [docs/cracks.md](docs/cracks.md). It marks the faults that are still open.

## Docs

- **Use it:** [Run it, and run a new crash](docs/run-it.md) · [Local set-up, ports, trouble](LOCAL_DEV.md) · [What each page looks like](docs/screens.md) · [Files](docs/layout.md)
- **Understand it:** [How it works](docs/how-it-works.md) · [Interfaces](docs/api.md) · [Services, data and limits](docs/services-and-data.md) · [Background](docs/background.md) · [Prior work](docs/prior-art.md)
- **Check it:** [Results](docs/results.md) · [Acceptance](docs/acceptance.md) · [We tried to cheat it](docs/attacks.md) · [Cracks in our own runs](docs/cracks.md) · [Exams](exams/README.md)
- **For the owner's own work on it:** [Working guide](CONTRIBUTING.md) · [Publishing](RELEASE.md) · [Security](SECURITY.md)

PolyForm Strict 1.0.0 licence ([LICENSE](LICENSE)). You may read it and run it for noncommercial purposes; you may not distribute it, change it or build new works on it.
