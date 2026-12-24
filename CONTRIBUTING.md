# Contributing

Issues are welcome. The [licence](LICENSE) does not allow changed copies, so pull requests from outside are not taken.

Set-up, ports and troubleshooting are in [LOCAL_DEV.md](LOCAL_DEV.md), publishing in [RELEASE.md](RELEASE.md), security reports in [SECURITY.md](SECURITY.md). [AGENTS.md](AGENTS.md) is the short version: what needs the owner's yes, what must not be edited, the known traps. It holds for people as well.

On this page: [set-up](#once-per-clone), [checks](#checks), [hooks](#the-git-hooks), [commit messages](#commit-messages), [starting](#before-you-start), [changes](#changes), [a fault](#fixing-a-fault), [a page](#changing-a-page), [a document or a rule](#changing-a-document-or-a-rule), [review](#review), [working together](#when-several-people-or-agents-work-at-once), [the report](#the-report), [decisions](#asking-for-a-decision), [issues](#issues), [CI](#when-a-check-fails-in-ci).

## Once per clone

```bash
scripts/setup.sh                      # asks before each step; or do it by hand:
python -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt
npm ci                                # the pages' checking tools
git config core.hooksPath hooks       # turns the two Git hooks on
```

`uv sync --locked` does the same as the pip line; `uv.lock` and `requirements.txt` with `constraints.txt` name the same versions.

## Checks

```bash
scripts/verify.sh --quick             # static checks and tests, before a commit
scripts/verify.sh                     # everything that needs no account, before a publication
scripts/verify.sh --only lint types   # some of them
scripts/verify.sh --list              # every case, also those that need an account
```

The cases are in [`tests/cases.toml`](tests/cases.toml), explained in [tests/README.md](tests/README.md). Each ends as PASS, FAIL or NOT RUN with the reason. The last line says `ALL CHECKS PASSED` only when every case ran, and `PARTLY CHECKED` when something was missing. Logs and a report go to `runs/verify/`. A slow case is left to finish; one that prints nothing for 20 minutes is stopped.

The tools (ruff, pyright, shellcheck) run at the versions in `pyproject.toml`: from the environment if `requirements-dev.txt` is installed, else through `uvx`.

## The Git hooks

- **commit-msg:** the staged files must be exactly the ones the last unfailed `scripts/verify.sh` checked (`--quick` is enough), so nothing slips in between the check and the commit. The message must have [the form below](#commit-messages).
- **pre-push:** a push to `main` needs a full, unfailed report for exactly that commit's files. Other branches are free.

## Commit messages

```text
fix(inbox): keep the card after a reload

What was wrong, what changed, how it was checked.

Bug-Case: C15
```

- **First line:** `<type>(<scope>): <subject>`, under 70 characters. Types: `feat`, `fix`, `refactor`, `docs`, `test`, `chore`, `perf`, `ci`, `build`, `style`, `revert`. The scope is the part and may be left out, except for a fix. Details go into the body.
- **While you work,** one commit for each kind of change: formatting, a dependency, documents and a fix are four commits. At publishing they are joined into the one commit of `main` ([why](docs/adr/0007-one-commit-on-main.md)); its body names every change that was folded in.
- **A fix** ends with exactly one `Bug-Case: <id>`: the row in [cracks.md](docs/cracks.md), the issue, or the case of an exam. One that changes only tests is a commit of its own and says `test only` in the first line.
- **A fix saved before it was tried everywhere** also has one `QA-Pending: <platform or scenario>` and one `Independent-Review: <who, or pending>`.
- **AI tools as co-authors:** a `Co-Authored-By` line only when the owner's own tool settings ask for it, and never with the name of a person who did not take part.

The hook checks the first line and the trailers. It lets Git's own messages (`Merge`, `Revert`, `fixup!`) through.

## Before you start

1. `git fetch origin`, and write down the full id of `origin/main` you start from.
2. Say in one sentence what the owner wants, and what you will check first. If it was given as a list, keep the list and tick it off as things are done, not at the end.
3. Name the scope: what changes, what must stay as it is, which files somebody else is working on. Work in your own clone or worktree when others use this one.
4. Read the code, its callers and its tests before you plan. A behaviour, a limit or a text on a page follows from a rule: name the rule of `policy/purchasing.md`, or write "no rule, because ...".
5. More than two files, or a new feature: three to five steps first. A change of several parts: a plan from [docs/design/template.md](docs/design/template.md), checked against the code of `main`, with the open questions answered before the first line of code.
6. A read-only task stays read-only. A task to fix the documents is no task to change the code.

## Changes

- The owner opens the pull requests, one change in each, with the [template](.github/pull_request_template.md) filled in. Class A is anything that touches orders, approvals, money or published pages; Class B is the rest.
- A fix starts with a test that fails without it ([below](#fixing-a-fault)); so does a feature where a test can say what is wanted.
- Code style: [docs/dev-style.md](docs/dev-style.md). Words sent to the model: [docs/prompts.md](docs/prompts.md). Routes: [docs/api.md](docs/api.md).
- One change of the rules, the labels, the scorer or a prompt at a time, or its effect cannot be told apart.
- A change to retries, time limits or the shape of stored data is written down and agreed before it is coded.
- A new outside service: read its terms on use of data, its quotas and its price first, and add it to the tables in [docs/services-and-data.md](docs/services-and-data.md).
- A new setting goes into `lookagain/settings.py`, `.env.example` and the table in `docs/run-it.md`; a test compares the three.
- A new dependency goes into `requirements.txt` and `pyproject.toml`, then `uv lock`, then the export lines at the top of `constraints.txt` and `requirements-dev.txt`.
- Recorded data (`runs/`, `records/`, answers and scores in `exams/`) is never edited. A new recording replaces the old one as a whole.
- English only, no emoji, and no keys, home folders or real addresses; `tests/test_no_secrets_in_tree.py` looks for them, also inside the packed records.

**Files where a mistake reaches further.** `.github/`, `hooks/`, `scripts/`, `policy/`, `lookagain/rules.py` and the lock files need the owner's agreement before they are changed, on their own and not as a side effect of something else. [`CODEOWNERS`](.github/CODEOWNERS) names them.

### Where to add what

- **A purchasing rule:** the next number after the last rule in `policy/purchasing.md` (the lines above it are quoted by number, so none may move), its values in `policy/purchasing.json`, the decision in `lookagain/rules.py`, tests in `tests/test_rules.py`. Then the replay and `python -m lookagain.attacks`.
- **A step of a run:** an activity in the `lookagain/activities_*.py` it belongs to, its name in `lookagain/activities.py`, and a new `is_patched` name in `lookagain/workflow_base.py`, so runs that are under way go on as before.
- **A route:** beside its kind in `lookagain/web_*.py`, its body and answer in `lookagain/schemas.py`, a row in [docs/api.md](docs/api.md).
- **An exam set:** `python scripts/exam_labels.py new exams/blind-<n>`, then [exams/LABELLING.md](exams/LABELLING.md) step by step.

The map of all files is in [docs/layout.md](docs/layout.md).

## Fixing a fault

1. **See it.** Repeat it on the unchanged code, with made-up data in a temporary folder. If you cannot, say so and change nothing.
2. **Narrow it down** with the run's `trace.jsonl` and `runs/logs/`: which step, which value was the first wrong one. Name the cause with file and line. For something slow, take the time of each step first.
3. **Write the test** and see it fail for that reason. A test that passes on the old code does not test the fault. Keep the output in `runs/fixes/<name>/` (not in Git).
4. **Fix it** with the smallest change, in one place, without tidying up around it.
5. **See it pass,** then run the tests beside it and `scripts/verify.sh`.
6. **Say how bad it is** and for whom, and what the evidence is: repeated here with made-up data, read in the code, or seen in a real run. **Write it down** in [docs/cracks.md](docs/cracks.md) if a run or a user could have met it: what was seen, how bad, how to repeat it, the test, what is still open.

If two fixes in a row did not help, stop. Write down what both took for granted and test that directly.

To run a new test on older code, use a copy, and check that Python really loads it:

```bash
git worktree add ../look-again-before <commit>
cp tests/test_new.py ../look-again-before/tests/ && cd ../look-again-before
python -c "import lookagain; print(lookagain.__file__)"      # must be inside look-again-before
python -m pytest -q tests/test_new.py                        # must fail
```

Remove the worktree afterwards. The same test on the same data in both folders is the evidence.

## Changing a page

- Say back what is wanted before you change it, in values: colour as hex, sizes in px, times in ms, opacity and scale in %. If the request is vague, ask for the value or the place, with a marked picture if that helps, and wait for the yes before you edit. Hover, expand and highlight always need it: each can mean several things.
- Read [docs/design/ui.md](docs/design/ui.md) and use its tokens and classes. Alternatives go to separate addresses, a revision stays at the same one.
- Look at it headless, in a temporary context, and save the pictures: 390 x 844 and 1280 x 800, light and dark where the page has both, and the normal, empty, loading and error state of what you changed. No sideways scrolling or overlap at 320, 360, 390 and 1280 px. Say whether `python -m lookagain.web` has to be started again to see the change: for its Python files yes, for a page a reload is enough.
- Look at it once more with reduced motion on, and read the computed durations; say which mode a picture or a film shows. A film is checked frame by frame at each scene, and the report says whether anybody listened to the sound.
- Put before and after side by side. Say which differences are meant; a difference nobody meant is a fault, also when it is not in what you changed.
- Click every way through it: home, each part, back to home, and every link.
- Read the code against a current public guideline for web pages (access, speed, handling), fetched that day, such as [WCAG 2.2](https://www.w3.org/WAI/WCAG22/quickref/), and give what you find as file and line.
- [docs/screens.md](docs/screens.md) has the current pictures and what the page tests cover. A passed component test is not a look at the page.

## Changing a document or a rule

- Open the file you describe; never quote code from memory. A fact from outside gets a direct link and the date it was read.
- One place holds a fact, the others link to it. When a behaviour changes, change `policy/purchasing.md` and `policy/purchasing.json`, `docs/how-it-works.md`, the tests and `docs/results.md` together, then search all documents for the old word.
- A rule that decides something is changed after it was agreed, not before; the design file comes first, then the code.
- A replaced rule stays readable as history with its date; the newest one is marked as the current one.
- Short sentences, the result first, bullets rather than wide tables: many readers are on a phone.
- After a larger rewrite somebody who did not write it compares it with the old text, for lost content and for steps that do not work. Hand over one line per file, and the sentences you left alone because you were not sure.

## Review

Every change is reviewed before it is published, by somebody who did not write it: a person, or a fresh session that can only read and gets the diff and the task, not the author's opinion. A separate security review is needed for orders and approvals (`lookagain/activities_*.py`, `lookagain/rules.py`, `policy/`), Stop and locks (`lookagain/safety.py`), stored data (`lookagain/graph.py`, `lookagain/memory.py`), everything that listens or holds a key (`lookagain/web*.py`, `lookagain/fal_openai.py`, `lookagain/nasiko*.py`), `scripts/*.sh` and `.github/`: who can call it, what it accepts, which secret it touches, what happens when the check itself cannot run. If no such reviewer is there, review it yourself, write `Independent-Review: pending` in the commit, and say so in the report.

1. **Fix the version.** Write down the branch, the commit or `git write-tree`, the files under review, and which behaviour must stay. Uncommitted changes of others are named and left out.
2. **Read twice:** does it do what was asked, and does it follow this repository's rules (`git show origin/main:AGENTS.md` has the published ones)? Read every changed file and what calls it, also when all tests are green. For a changed behaviour, write the way from the button or the command to the changed line as file and line.
3. **Try to break it.** Kill it, send it twice, take the answer away, give it the wrong key. A second model or a second reader is worth most here; settle a dispute with a test.
4. **Report** each problem as *what is wrong, what follows, how to fix it*, with file and line, the rule it breaks and a way to see it. Two grades: **Blocking** and **Should fix**. No taste, no "might one day".
5. **Check each finding** before acting on it. What cannot be reproduced is not fixed, and is listed as such. What is real gets the smallest fix and a test.
6. **Again,** with a new reader on the new version, until one finds nothing to fix. The result holds for exactly that version (its commit or tree id); any later change, also one made to please a check, needs another round.

Finding and fixing are two tasks. A review does not start a fix by itself, and it allows no commit or push.

A finding ends as one of: **Fixed** (with the test), **False positive** (with the proof), **Not reproduced**, **Out of scope** (with the reason), **Waiting** (for what, from whom), **Withdrawn** (a decision made it void; it is marked, not silently removed).

**What to look at**

- *Logic:* the normal way, a crash at each step, the same event twice, late and out of order, empty input, the old workflow version.
- *Security:* who may call it (`docs/api.md`), limits on size and number of calls, what a log or a trace may show, supplier text treated as data, every new setting in the three places named under [Changes](#changes).
- *Load:* what grows with lines, runs or time; what happens when a service is slow.
- *Tests:* does the new one fail without the change; does it use made-up data in a temporary folder; is anything risky left without one.
- *Size:* is every line needed; what could be deleted or merged.

## When several people or agents work at once

- **Split by file.** No file belongs to two. Fixes that do not touch each other may go to separate workers; a single fix, a chain or overlapping ones stay with one. A session starts helpers only when the task asks for it.
- **A helper** edits its files, runs tests and reports to whoever sent it. It does not commit, push, write to others, or start or stop a service.
- **A shared list** is added to at its end, never rewritten. Read it first and add only what is new; mark a duplicate for merging and delete only your own copy.
- **At the end** one session stops the helpers, joins the parts, runs `scripts/verify.sh` itself, and only it commits.
- **Git without questions:** no `add -p` or `rebase -i`. To stage part of a file, save `git diff -- <file>`, keep the parts you want, and use `git apply --cached`.

## The report

Result first, short, in plain words, for somebody reading on a phone. Name each thing you did on its own.

1. **GO, PARTIAL or NO-GO** and one sentence, with the time in UTC and the full commit.
2. **What was done**, with links, and what a visitor sees differently.
3. **What was checked:** command and result as counts (n of n), on which machine and version, how long it took, and the cases that must fail and did. A check that did not run is "not run"; "empty because the command failed" is not "found nothing".
4. **What was not done** and what nobody has looked at yet: not committed, not pushed, nothing published, no run with a real model, not tried on a real phone.
5. **Review:** rounds, findings and how each ended, and the version that was approved.
6. **What is needed from whom,** and how to go back.

After a commit it also gives: the commit, its parent (or "none, the only commit"), its tree (`git rev-parse HEAD^{tree}`), the number of files, whether `shasum -c` of the newest set's `frozen.sha256` passes, the target branch, whether it was pushed, and which temporary worktrees and branches are gone, or why not. After a change in `lookagain/` it says whether the console or a worker has to be started again.

After work on documents it has one line per document, *changed: how* or *no change needed*, and a list "not sure, left as it was", or "none".

Before you call a tool or a service unavailable, look for it and make one real call that only reads; quote the error it gave.

Say for each fact whether you measured or read it yourself, somebody else reported it (who), or you conclude it. State its scope: one step is not the whole run, one version or system is not another. Quote a commit id only after comparing it with the source.

Use exact words, each with the time it was checked: *changed* is not *committed*, *committed* is not *pushed*, *pushed* is not *published*, *published* is not *checked on the public page*, and *tests passed* is not *accepted*. The person or session that made a change does not accept it.

Whoever takes over gets links instead of retelling, the commit, what is checked and what is not, the way back, and who reviews and who accepts.

During long work report only what is new, and a blocker at once: what is blocked, what follows, what is needed. Keep one line per decision (what, why, evidence, result) in `runs/fixes/<name>/decisions.tsv`. If something you promised cannot be done, or you reported something wrong, say so where you said it.

## Asking for a decision

Do what can be undone, and report it. Ask before what cannot, and before anything that costs money, is seen by others, or touches what was put on hold. Read the documents first; then put all open questions together, one line each, with two to four options, what each leads to, and your recommendation. Give evidence, not the answer you expect. If a plan is long, add the short version that can be answered with a number.

- Say what cannot be undone, and how it could be put right afterwards.
- Tell the owner which page and which button, not which parameter.
- The newest word of the owner counts, and only for what it names. Two rules that contradict each other are a question, not a choice.
- A hold has three parts: who said it, what must not be done, what ends it. Not finding it written down does not mean there is none.
- Record a decision that lasts in [docs/adr/](docs/adr/README.md).

## Issues

The bug form asks for the place, how bad it is, how big the fix looks, how you know, the steps, what you expected and what you got. Write what you saw as text and paste logs as text.

| How bad | Means |
|---|---|
| Blocker | An order is sent twice, or without a valid approval, or while Stop is on; or a secret is exposed. Everything else waits |
| High | A run cannot finish, or a check passes that should fail |
| Medium | Something is wrong but there is a way around it |
| Low | Wording, layout, a rare nuisance |

Each issue has one of these labels:

| Label | Means | Goes on when |
|---|---|---|
| `needs-triage` | Nobody has looked yet | The owner has read it |
| `needs-info` | A question to the reporter is open | It is answered; without an answer it is closed after 30 days |
| `ready` | Reproduced, with a clear way to see that it is fixed | Someone takes it |
| `wontfix` | Looked at and left as it is, with the reason | |

A pull request has one of three labels, never two. The owner makes them once ([settings](RELEASE.md#repository-settings)).

| Label | Colour | Means |
|---|---|---|
| `review:blocked` | `#d73a4a` | A Blocking finding is open |
| `review:pending` | `#fbca04` | Waits for a reader, or changed after the last review |
| `review:ready` | `#0e8a16` | A reader found nothing left to fix in exactly this version |

## When a check fails in CI

Open the job's artifact `verify-<commit>`: `report.json` names the case and its log lies beside it. [investigations/ci.md](investigations/ci.md) lists the failures met so far with their cause and fix. Add yours when the cause was not obvious.

1. Get the evidence onto your machine: the failing case, its line and message, and whether the job started at all (`gh run view <id> --json jobs,headSha,attempt`; read only, once, not a watch).
2. Name the kind before you change anything: changed test data, a time limit, no machine was given, an install that timed out, a stand-in that no longer matches, or this machine only.
3. Run it again at most twice, and once when you were asked for "once more".
4. A test that fails only on your machine while CI passes the same commit is your machine (load, leftover processes). CI's result counts then; do not claim a full pass of your own.
5. Report the kind, where the evidence is, what you changed, what you did not, and which checks are still open. A failure that `main` has too is reported as that, not hidden.
