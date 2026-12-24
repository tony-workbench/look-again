# <Topic>

- **Status:** draft, agreed, being built, done, dropped. Version 1, <date>
- **Task:** <link>
- **Baseline:** `main` at <full commit id>; public site at <full commit id>; checked against this code on <date>
- **Written by / reviewed by / decided by:** <"nobody yet" is an answer>
- **Goal in one paragraph:** what a person can do afterwards, and how they would notice.

## 1. What weighs on it

- *Goal:* what it is worth, and for whom.
- *What exists:* for each part, with file and line: used as it is, to be changed or added, cannot be promised.
- *Limits:* time, people, accounts, money, what must not be touched.
- *Risks:* what goes wrong when it is built wrongly, by file and behaviour. Name every side effect.

## 2. What stays true

The behaviours, rule numbers (`policy/purchasing.md`) and recorded runs that must not change, and the test of each.

## 3. The way chosen

One recommendation, small enough to finish. Say what was left out on purpose, and which other ways were looked at.

- *Flow:* a figure (SVG, readable in light and dark) with the failure, timeout and recovery branches.
- *Data:* what is stored, where, how long. Can a run that is under way go on? A new form of storage is agreed with a second reader first.
- *Interface:* routes with body, answer and errors ([api.md](../api.md)), trace events, settings.
- *Time limits:* every outer limit, and that the retries fit inside.
- *Words to the model:* [prompts.md](../prompts.md).

## 4. Units of work

In the order they depend on each other; what is safe and useful alone comes first, what waits for a decision or a live run last.

| Unit | What it covers | Files | Needs | Accepted when | Check | State |
|---|---|---|---|---|---|---|

Every file that will change is in this table. For each unit keep: baseline, test command and result, before and after. What was not checked stays open.

## 5. Tests

| Scenario | Expected | Test or evidence |
|---|---|---|
| The case itself | | |
| Its neighbours: crash, twice, late, refused, old workflow version | | |

## 6. Effort

Ranges of working time, building and checking apart, extras apart, with the premises (how many people, which systems). An estimate is not a delivery date.

## 7. Going back

The step back for each unit, and what stands in when the way chosen does not work.

## 8. Now, and waiting

What can be done now. For everything else: what is missing (data, account, live run, decision) and who supplies it.

## 9. Decisions needed

One line each: the question, A or B, what each leads to, the recommendation. Then the same in five sentences that can be answered with a letter. Decisions made are written here with their date, and the version goes up.

## 10. Record

What was run, on which commit, with which result; who reviewed which version; **go** or **no go** and why.
