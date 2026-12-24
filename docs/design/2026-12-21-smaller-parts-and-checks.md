# Smaller parts, and checks that say what did not run

- **Status:** done. Version 2, 2026-12-21
- **Baseline:** `main` at 79fd4a304c9f762e213d519c6ee5b7060e74cea2
- **Review:** reviewed by readers who did not write the change. No go or no-go was given before the work started, and this page records no verdict; publishing is the owner's decision
- **Written:** during the work, as a record of it, not as a plan before it

**Goal.** Somebody new finds the place to change something, can set the project up without help, and can trust the last line of the checks. What a run does stays as it was, except where a fault was found.

## 1. The problem

- **Large files.** Six modules in `lookagain/` had more than 500 lines, `activities.py` 1,085.
- **Scattered settings and prompts.** Environment variables were read where they were used, and the texts for the model stood between the code.
- **Silent gaps in the checks.** `scripts/verify.sh` left a check out without a word when a program was missing, so a good last line could hide it.
- **Publishing by hand.** A publication was a push, with no fixed steps before or after it.

## 2. What had to stay true

| Behaviour | Seen with |
|---|---|
| One line is never ordered twice, nothing goes out without an approval or while Stop is on; the one known gap is in [the order's life cycle](order-life-cycle.md#what-the-promise-rests-on) | `tests/test_place_order.py`, `tests/test_breaks.py`, `tests/test_safety.py`, `python -m lookagain.attacks`, `python -m lookagain.stops` |
| The recorded runs replay with the same verdicts, the two known failures included | `python -m lookagain.replay s0-look_again --supplier-saved --nasiko-saved`, `scripts/verify.sh` |
| Workflow and activity names are those in recorded histories | `test_the_registered_names_are_the_ones_recorded_histories_use` |
| Stored exam scores come out the same | `tests/test_exam_score.py` |
| The numbers in the README and `docs/results.md` come from recorded files | `tests/test_readme_numbers.py` |

## 3. What was decided

Split along the jobs that were already there, move what was scattered into one place each, and let every check end as PASS, FAIL or NOT RUN.

| Was | Now |
|---|---|
| `lookagain/activities.py` | a list of names; `activities_order`, `_approve`, `_cards`, `_acks`, `_delivery`, `_base` hold the steps, `supplier.py` the one supplier call |
| `lookagain/workflow.py` | registers; `workflow_run`, `_lines`, `_build`, `_base` |
| `lookagain/harness.py` | the command; `harness_run`, `_people`, `_result`, `_options` |
| `lookagain/web.py` | the console app; `web_guard` (who may ask), `web_live`, `web_inbox`, `web_runs`, `web_state`, `schemas` (every body and answer) |
| `lookagain/model.py` | the four jobs; `prompts` (all texts), `model_routes` (the services), `model_checks` and `text_numbers` (the checks) |
| settings read where they were used | `settings.py`, `.env.example` and a table in `docs/run-it.md`, compared by a test |
| `scripts/verify.sh` with its own list | `tests/cases.toml` and `scripts/verify.py`, with a report for each run |
| a push by hand | `scripts/publish.py`: shows, asks, pushes, compares, records |

The branches a run takes when something fails are in [the figure](run-and-failures.svg); one order line has [a model of its own](order-life-cycle.md).

## 4. Alternatives

| Alternative | Why not |
|---|---|
| Leave the large files and only describe them | A description does not make a change smaller |
| Rename the workflow and its activities to match the new files | Runs that are under way, and recorded histories, know them by the old names |
| Ask the manager before an order is sent again after a kill, as after a timeout | It would close the known gap, but it changes behaviour that the recorded runs show. It stays [an open question](../acceptance.md#for-the-owner-to-decide) |
| A new service, another storage, a new look for the recorded pages, a second scenario | None is needed for the goal |

## 5. Risks

| Risk | What guards against it |
|---|---|
| A renamed activity stops runs that are under way | The test of the registered names, and `is_patched` for a changed path |
| Moved lines in `policy/purchasing.md` break the rule quotes in recorded runs | The rules keep their lines; `tests/test_rules.py` compares them with the rules as data |
| A changed text to the model makes old exam scores say nothing about the new one | Prompts have a version. Version 2 was measured by blind-17, and [the results](../results.md#the-model-on-cases-it-has-not-seen) say which code each score belongs to |
| New code reads old runs differently and passes them for the wrong reason | Control cases that must fail |
| A publication breaks the site | `scripts/publish.py --rollback` puts the commit before it back |

## 6. How it is checked

`scripts/verify.sh` runs the cases of `tests/cases.toml`, and names each one that did not run. New behaviour has a test beside it. The results belong to the commit they ran on: `runs/verify/<time>/report.json`, and in CI the artifact `verify-<commit>`.

**Not run for this change:** a live run on Catalyst, a whole run with a real model, a real phone. The exam blind-17 was run on 2026-12-22; its score is for the code of that day.
