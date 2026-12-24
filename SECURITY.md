# Security

Look Again is a demonstration. Its supplier, prices and people are simulated, and it has no hosted service: the public pages run in the visitor's browser and send nothing anywhere.

## Report a problem

Use [a private report](https://github.com/tony-workbench/look-again/security/advisories/new), not an issue. Say which commit, what an attacker can do, and the steps. If a key or another secret is exposed, say so in the first line. The latest commit on `main` is the only version that gets fixes.

## What counts

Most of all: an order sent twice, sent without a valid approval, or sent while Stop is on; a way for text in an offer to change what is ordered; an inbox key that opens more than the inbox; a secret in a file, a log or a trace.

Not covered: another program or user on the computer that runs the stack. The local services trust everything on that machine; see [LOCAL_DEV.md](LOCAL_DEV.md#who-can-reach-what).

## What is in place

- What the gate stops, tried out: [docs/attacks.md](docs/attacks.md).
- Who may call which route: [docs/api.md](docs/api.md). What the agents can reach: [docs/agent-capabilities.md](docs/agent-capabilities.md).
- Secrets: `tests/test_no_secrets_in_tree.py` reads every tracked file and every file inside the packed records.
- Packages: fixed versions with hashes in `uv.lock`; CI looks for known vulnerabilities and keeps a package list (CycloneDX) with every run.
- Programs: Relate and Dapr are started only when their SHA-256 is the pinned one.
- CI: actions are pinned to commits, jobs can only read, and no job has a key.

If a secret was committed: revoke it at the provider first, then remove it from the history. Removing alone does not help.
