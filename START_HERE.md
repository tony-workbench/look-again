# Start here

## 1 minute

[Open Look Again](https://tony-workbench.github.io/look-again/demo/), press **Use the sample**, **Send for signatures**, sign, then **Pull the plug** while it orders. When it comes back you see a plain restart's bill next to Look Again's: the order that was out is asked about, not sent again.

## 5 minutes

| Step | Command or link | You should see |
|---|---|---|
| Walk the recorded run | [The run, step 7](https://tony-workbench.github.io/look-again/demo/live.html#story/7) | Rulegate's walk for line 123: no lookup since the send, so **do first: look the order up**. Press **Without this rule**: it says **allow**, and 2 of 14 tries to cheat get through |
| Check the recorded run | `python -m lookagain.replay s0-look_again --nasiko-saved --supplier-saved` | 3,363 trace records, 326 decisions made again, 0 different, 162 orders, 0 sent twice, `OK` |
| Check the control | `python -m lookagain.replay s0-plain --supplier-saved` | Exit code 1: the display order (line 123) at the supplier twice |
| Try to cheat it | `python -m lookagain.attacks` | 14 of 14 tries stopped, 3 honest orders through, and 8 of 8 tries to mislead the model caught, with why |
| Everything at once | `scripts/verify.sh` | `ALL CHECKS PASSED (10)` |

Setup for the commands, once: Python 3.11 to 3.13, `python -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt`. No accounts, keys or running services.

## 15 minutes

- [`lookagain/rules.py`](lookagain/rules.py) (about 250 lines): how every order becomes a question to Rulegate, and [`policy/purchasing.md`](policy/purchasing.md), the nine rules it answers from.
- [`lookagain/activities.py`](lookagain/activities.py), `place_order` and `_settle_unknown`: the send, and the lookup before any resend.
- [`lookagain/replay.py`](lookagain/replay.py): the check that makes every decision again from the trace alone.
- [docs/attacks.md](docs/attacks.md) and [docs/cracks.md](docs/cracks.md): what we tried against it, and what went wrong in our own runs.

## What to check

| What | Where to see it | Command or test |
|---|---|---|
| A crash mid-order buys nothing twice | Step-by-step page, step 7; README table | `python -m lookagain.replay s0-look_again --supplier-saved`; `tests/test_breaks.py` |
| It is measured against other ways of recovering | [README, Results](README.md#results) | `tests/test_readme_numbers.py::test_the_four_ways_table_matches_the_scoreboard` |
| Every order is checked against written rules, and each rule earns its place | Step-by-step page, steps 7 and 8; [docs/attacks.md §5](docs/attacks.md#5-without-each-rule) | `python -m lookagain.whatif s0-look_again`; `tests/test_attacks.py` |
| A Rulegate check only reads | [docs/attacks.md](docs/attacks.md) | `tests/test_attacks.py::test_a_rulegate_check_only_reads` |
| A person can stop it, and Stop holds | [docs/attacks.md §4](docs/attacks.md#4-stop-measured) | `python -m lookagain.stops`; `tests/test_safety.py` |
| The model cannot spend money or change the manager's options | [docs/attacks.md §3](docs/attacks.md#3-a-model-that-obeys-the-supplier) | `python -m lookagain.attacks` |
| The checker catches broken runs | [docs/results.md](docs/results.md#results) (checking the checker) | `exams/judge-4/results.json`; `scripts/judge_exam.py` |
| The model on cases it has not seen | [docs/results.md](docs/results.md#stopping-it-and-checking-it-afterwards) | `exams/blind-16`; `python scripts/exam.py exams/blind-16 --score-only --model gemini-4-hydrogen` |
| A new crash, live | [docs/run-it.md](docs/run-it.md#run-it-live) | `python -m lookagain.harness --mode look_again` (needs the stack and a model key) |

## Where things are

| Item | File |
|---|---|
| Licence (MIT) | [LICENSE](LICENSE) |
| Runs with no keys | [the browser app](https://tony-workbench.github.io/look-again/demo/), `scripts/verify.sh` |
| Recorded runs and their traces | `runs/`, `records/` |
| The rules, for people and for Rulegate | [policy/purchasing.md](policy/purchasing.md), `policy/purchasing.json` |
| No secrets in the tree | `tests/test_no_secrets_in_tree.py` |
| A clean clone runs the README | `scripts/fresh_clone_check.sh`, and the `fresh-clone` job in [CI](.github/workflows/check.yml) |
| Video | [watch.html](https://tony-workbench.github.io/look-again/demo/watch.html) |
