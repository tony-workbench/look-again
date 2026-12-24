<!-- Fill in what applies and write "none" where there is nothing; an empty field reads as forgotten. -->

**Kind of change** (tick one)

- [ ] **Class A**: a feature, a changed behaviour, or anything that touches orders, approvals, money or published pages. Fill in 1 to 4.
- [ ] **Class B**: a small fix, a refactor without a change in behaviour, tests or text. Fill in 1, 3 and 4.

## 1. What it is for

- Source (issue, plan or design; needed for a feature):
- What changes, in two or three sentences:
- Where it differs from the source, and why:

## 2. State and acceptance (Class A)

- [ ] Development and my own tests are finished on this branch.
- How it is accepted after the merge (which page or run, what must be seen):
- Who does that:

## 3. Test report

A missing count, commit or scenario row, or a part that was not tested and is not named, stops the merge.

Commit tested (full id):

| Command | Passed | Failed | Skipped or not run, and why |
|---|---|---|---|
| `scripts/verify.sh` | | | |
| `scripts/crash_run.sh` (when a run's behaviour changes) | | | |

| Scenario | What was done | What was seen | Needs checking later |
|---|---|---|---|
| | | | |

- For a fix: how the fault was reproduced before, and the same steps after it:
- Neighbouring behaviour checked again:
- For a page: pictures before and after of the main, the empty and the error state:
- Remaining points that do not block:
- Follow-up list (every row above that needs checking later):

## 4. Before and after the merge

- Stored data that changes shape (SQLite, Relate, packed records):
- New settings or secrets (`lookagain/settings.py`, `.env.example`, `docs/run-it.md`):
- Can runs that are under way go on with the new code, or do they have to finish first:
- How to go back, and what else is touched if it goes wrong:
