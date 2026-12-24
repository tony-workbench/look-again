# Code style

The checks win over this page: `ruff.toml`, `pyrightconfig.json` and `scripts/verify.sh`. What they cannot see is here. Background, where a question stays open: [PEP 8](https://peps.python.org/pep-0008/) as `ruff` 0.17.7 applies it, and the [ShellCheck wiki](https://www.shellcheck.net/wiki/) for shell. Where they differ from this repository, follow the file you are in.

## Everywhere

- Say what the thing does, in words of [the glossary](glossary.md). A name of a function is a verb and what it acts on.
- A comment gives a reason the code cannot show. `shortcut:` marks a known limit and says when it stops being good enough.
- Get the shape of the data right first; the logic follows from it. Look a stored shape up in the code, do not write it from memory.
- As few layers, and as little state to keep in mind, as the job allows. Before adding, delete what is dead or checked twice.
- One place for a rule, a number, a text. A number that looks chosen gets a name and its reason.
- Fail closed: if it is not known whether something is allowed, it is not. Do not swallow an error; say what happened and what to do.
- Look for something that already does it before you write it: in this repository, in the standard library, in what is installed. A new package needs a reason and a place in the lock file.
- No branch for a case that cannot happen, no setting nobody asked for.
- Messages for people: what is wrong, then what to do. Text on a page follows [the page guide](design/ui.md).

## Python

- Functions up to about 50 lines, files under 800. Split where the job changes, not to meet the number.
- Types on every function. No `Any` and no `type: ignore` to silence a real problem; read outside data through `lookagain/schemas.py` or `lookagain/records.py`.
- Settings only through `lookagain/settings.py`, times and limits in `lookagain/config.py`, log lines through `lookagain/log.py`, Cypher in `lookagain/cypher.py` or `lookagain/graph.py` with parameters.
- Every call to the outside has a time limit. A call that changes something outside is never repeated by itself.
- In a workflow function: no clock, no random number, no file, no network. That belongs in an activity. `is_patched` comes first.
- Catch the errors you expect by name. A caught error is logged with its code, never with the text of a request.
- Several threads: a lock, or data nobody changes.

## Browser JavaScript

- Plain modules as in `demo/shared/` and `web/static/`, no framework and no build step. `npm run typecheck`, `npm run lint` and `npm run format:check` must pass.
- Text from outside goes into `textContent`, never into `innerHTML`.
- A button is a `button`. Everything works with the keyboard, and motion stops when the visitor asked for less.
- Every request has a time limit and shows three states: on its way, done, did not work.

## Shell

- `set -euo pipefail`, quoted variables, `shellcheck` clean. Longer than a page or with a list: write it in Python.
- Say what was not run. A missing program is never a pass.
- Stop only processes the script started, by their id.

## Tests

- The name says the behaviour. One reason to fail.
- Made-up data in a temporary folder; no network, no account, no dates that run out.
- Test what a user or a run would notice. Do not repeat the code in the test.
- See it fail once without the change. [tests/README.md](../tests/README.md) has the kinds of tests and how to run one.
