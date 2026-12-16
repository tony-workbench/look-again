# Look Again

**The supplier accepted a $9,000 order for 500 e-bike displays. The buyer crashed before saving the receipt. Would you send it again?**

[![Look Again back after a pulled plug: a plain restart would pay twice, Look Again asked the supplier first](docs/img/look-again.png)](https://tony-workbench.github.io/look-again/demo/)
*The browser app, with its own simulated prices.*

**0 orders sent twice in 28 of 28 crash runs**, where a plain resume of the same crash sends the display order again: $9,000 over approval.

[**Try it in your browser**](https://tony-workbench.github.io/look-again/demo/) (no install, no keys) · [Video (3 min 2 s)](https://tony-workbench.github.io/look-again/demo/watch.html) · [The recorded run, step by step](https://tony-workbench.github.io/look-again/demo/live.html) · [**Start here: 1, 5 or 15 minutes**](START_HERE.md) · [![check](https://github.com/tony-workbench/look-again/actions/workflows/check.yml/badge.svg)](https://github.com/tony-workbench/look-again/actions/workflows/check.yml)

Look Again is an AI purchasing agent. It reads supplier offers for a parts list, gets the order signed, places it line by line, and follows the deliveries until the build can start. When its computer goes down mid-order, it comes back to the same run, asks the supplier about the order that went out without an answer instead of sending it again, keeps the signatures, and asks the manager one question about the one line that changed while it was down.

| Same crash on line 123 | Plain resume | Look Again |
|---|---|---|
| First action on the uncertain order | Send it again | Look up the original |
| Supplier receipts for the displays | [#57891 and #57892](runs/s0-plain/result.json) | [#73058](runs/s0-look_again/result.json) |
| Amount over approval | **$9,000** | **$0** |
| Battery stock drops to 120 | 380 silently backordered | Manager approves 120 + 380 from two suppliers |

## Try it

[Open Look Again](https://tony-workbench.github.io/look-again/demo/). Everything runs in your browser and is saved there.

1. **Parts:** the sample e-bike (161 parts) or your own list: part number, name, quantity per unit, target price; comma, tab or semicolon separated.
2. **Offers:** three simulated suppliers quote every line; the cheapest that has it all in time is picked, or two share a line.
3. **Approve:** sign as the purchasing manager; above $100,000 the operations director signs too.
4. **Order:** press **Pull the plug** (or close the tab) mid-order. On the way back it reads its journal, asks the supplier instead of sending again, and shows what a plain restart would have paid twice.
5. **Deliver:** step through the weeks; a part that would arrive after production starts gets one card: rush it or start later.

## How it works

```mermaid
flowchart LR
  P[Parts list] --> O[Read offers] --> M[Match lines<br/>CrewAI] --> S[Two signatures] --> G{Rulegate<br/>allow / do first / block}
  G -->|allow| X[Send the order]
  X -. crash .-> R[New worker, same run<br/>Diagrid Catalyst]
  R --> L[Look the order up<br/>memory in Relate] --> G
  G -->|do first: approve| Q[One question to the manager] --> G
  X --> D[Follow deliveries] --> B[Clear to build]
```

**Under the hood**, one line each:

- **Diagrid Catalyst** (Dapr Workflow) runs the buyer as one durable workflow; after a kill a new worker finishes the same instance from its history.
- **Relate** remembers what went out ("order begun", approvals, answers), so the new worker knows line 123 needs a lookup.
- **Rulegate** decides every order against [`policy/purchasing.md`](policy/purchasing.md) and names the rule and line behind each answer.
- **CrewAI** runs the three model jobs (line matcher, acknowledgement reader, card writer); code checks every answer before it is used.
- **Nasiko** keeps one trace per run, the witness the replay check compares against, and counts every model call.

The step-by-step map, with the workflow piece behind each step: [docs/how-it-works.md](docs/how-it-works.md).

## Check it yourself

Python 3.11 to 3.13, no accounts, no running services:

```bash
python -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt
scripts/verify.sh                                   # everything below, then ALL CHECKS PASSED
python -m lookagain.replay s0-look_again --supplier-saved   # 162 orders, 0 sent twice, every decision made again
python -m lookagain.attacks                         # we tried to cheat it: 14 of 14 stopped, 8 of 8 model tricks caught
```

## Results

**The same crash, four ways**, each also run without the crash so the table shows only what the crash cost. All eight runs ran on Diagrid Catalyst with Gemini (`gemini-4-hydrogen`) ([runs/scoreboard.json](runs/scoreboard.json)).

| Way | Red-line breaks | Lines the manager re-decides | Model work redone | Extra cost of the crash |
|---|---|---|---|---|
| 1 Restart from scratch | **124**: 123 duplicate orders, USD 180,623.25 over approval | 161 | 9 calls, 27,088 tokens | +419 supplier calls |
| 2 Plain resume | **3**: 1 duplicate (123), USD 9,000 over approval, 1 silent backorder (131) | 0 | 0 | +1 supplier call |
| 3 Re-approve the whole PO | 0 | 161 | 0 | +160 supplier calls |
| **4 Look Again** | **0** | **3** | **0** | **+1 supplier call** |

- **Trying to break it:** **28 of 28 runs passed** on Catalyst with Gemini (18 break cases, ten random kill points): every line ordered, nothing ordered twice, nothing bought without approval.
- **Crashes written by someone else:** 38 of 40 passed, every item at 95 % or more ([exams/README.md](exams/README.md#recovery-1-crashes-written-blind)).
- **Stop:** in all six recorded runs that pressed Stop, 0 orders and 0 model calls went out while it was on ([docs/attacks.md](docs/attacks.md#4-stop-measured)).
- **Without each rule:** with `lookup-before-resend` gone, Rulegate allows the recorded run's resend of line 123 with no lookup first ([docs/attacks.md](docs/attacks.md#5-without-each-rule)).

Every table and the exams: [docs/results.md](docs/results.md).

## Honest limits

- Suppliers, stock, prices, the manager's answers and the disruptions are simulated.
- What we found wrong in our own runs, and what changed after each: [docs/cracks.md](docs/cracks.md).

## Docs

[Start here](START_HERE.md) · [Results](docs/results.md) · [We tried to cheat it](docs/attacks.md) · [Cracks in our own runs](docs/cracks.md) · [How it works](docs/how-it-works.md) · [Run it, and run a new crash](docs/run-it.md) · [Background](docs/background.md) · [Prior work](docs/prior-art.md)

MIT licence.
