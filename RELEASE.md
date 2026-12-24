# Publishing

The public site is GitHub Pages, served from the root of `main`. A push to `main` is a publication.

```bash
scripts/verify.sh                     # must end without a failure on exactly the files of the commit
git commit                            # then the tree must be clean
python scripts/publish.py             # shows, asks, pushes, waits, compares, records
```

`publish.py` stops before the push when the tree has changes, when no full unfailed report stands for the commit, or when the site does not serve what `main` holds now. Then it:

1. lists the changed files, those visitors see by name,
2. asks you to type `publish` and the commit,
3. keeps the old commit as a Git bundle in `runs/releases/`,
4. pushes, and only if `main` is still the commit it showed,
5. reads `main` back and waits up to 15 minutes for the site,
6. writes `runs/releases/<time>.json` and a line in [docs/releases.md](docs/releases.md) right after the push, still marked "not compared yet",
7. compares the SHA-256 of every served file with the commit and completes both. Commit the line with the next change.

The record holds both commits, the time to the millisecond, every file's hash, the changed folders and files the site does not serve (`changed_outside_the_pages`), and the seconds from your yes until the last file was compared (`took_s`).

## Before it: the owner's yes

Nothing is published without the owner's clear yes to this commit. Finished work, passed checks, a yes to commit, pressure of time, or a yes to an earlier version are not that. This holds for the smallest fix too. Whoever asks shows:

- the full commit, the commit that is public now, and `git diff --stat <public> <new>`: every page that changes for visitors, and every file that is removed. A push makes two things public at once, the repository and the demo pages;
- what was tried on exactly this commit, step by step, and what was seen, with pictures. "Works" is not enough. If the commit changed since, it is checked again;
- that somebody other than the author went through it, served locally: `python -m http.server -d . 8750`, then `http://127.0.0.1:8750/demo/`;
- how to go back.

Then ask one question with "publish" as one of the answers, and wait. If it is unclear what is meant, or the owner's last word and the state of the checks do not fit together, do not publish; say why.

`main` holds one commit that is replaced each time ([why](docs/adr/0007-one-commit-on-main.md)), so an old checkout could overwrite a newer site. `git fetch origin` first; `publish.py` pushes only if `main` still holds the commit it showed you. Compare the files that should have stayed the same (`git diff --name-status`), the recorded demo above all.

If the result of a push is not clear, do not push again. Read what `main` and the site hold (`git ls-remote origin main`, `python scripts/publish.py --check`), then decide. If somebody else has pushed the same commit, it is not your publication.

## After it

Open [the demo](https://tony-workbench.github.io/look-again/demo/) in a private window, from another network if you can: place the sample order, pull the plug in the middle, come back. A second person or a separate session should do the same and run

```bash
python scripts/publish.py --check     # reads the public site and compares it with main; changes nothing
```

Follow both to their end, the checks in CI and the Pages build; a finished build or an answer 200 does not say which version is served, only the comparison does. Check that the short address (`https://tony-workbench.github.io/look-again/`) leads to the demo, that the four pages (`demo/index.html`, `live.html`, `walkthrough.html`, `watch.html`), the links in the README, the share picture and the video load without an error, at a phone's width too, and put one order through. A fix of the demo is done when the case that failed works on the public page.

CI does this comparison by itself after every push to `main` and once a day (`.github/workflows/site.yml`).

## Going back

If the site is broken, tell the owner; with their yes go back first and look for the cause afterwards. Nothing goes back by itself. Something that was published without a yes is put back before it is discussed:

```bash
python scripts/publish.py --rollback            # the commit before the last publication
python scripts/publish.py --rollback <commit>   # another one
```

Each rollback without a commit goes one publication further back. With one, it takes only a commit from the records or from `main`'s history. It shows, asks, pushes, compares and records in the same way. How long going back takes was not measured; the script waits up to 15 minutes for the site. The old commit comes from this clone or from its bundle in `runs/releases/`.

By hand, if the script itself is the problem:

```bash
git fetch runs/releases/<commit>.bundle refs/releases/<commit>
git push --no-verify --force-with-lease origin FETCH_HEAD:main
```

`--no-verify` is needed here: the hook wants a check report of the exact files, and the older version has none on this machine. It was checked and public before.

## Reporting a publication

Use these words, each with its time in UTC:

| State | Means | Seen with |
|---|---|---|
| committed | on this machine only; say "not pushed" when you hand it over | `git log -1` |
| pushed | `main` holds it | `git ls-remote origin main` gives the same full id |
| site updated | the public files are those of the commit | `N of N files match` |
| checked | somebody went through the public pages | who, when, which steps |

"Read back" is only written when it was read back. Until the last row is true, write "public page not checked yet".

The report gives the address, the published commit and the one before it (full ids), what changed and what did not, the number of checks passed, the line `N of N files match`, links to the CI run and the Pages build, whether a conflict came up, and what was not checked. When several commits were folded into one, it lists them and names the old head to go back to. All ids and times are in the record. When nothing was published, the report says that: "not pushed, nothing published".

## Repository settings

These are switched on by the owner on GitHub, under Settings. No file in this repository can switch them on, and this list does not say that they are on: read them back. Every command in the last column only reads; first set the address:

```bash
R=repos/tony-workbench/look-again
```

**These do not go with a single commit that is replaced on `main`** ([ADR 0007](docs/adr/0007-one-commit-on-main.md)): a rule that asks for a pull request or blocks a forced push also stops `scripts/publish.py` and its `--rollback`, and an empty bypass list leaves no way around it for the owner either. Before they are switched on, three things change first: a new decision that replaces ADR 0007, `publish.py` publishing by a pull request, and going back by a pull request that reverts. They are marked *after ADR 0007*.

### `main`

One ruleset, active, for `refs/heads/main` only.

| Setting | Value | Why | Read back |
|---|---|---|---|
| Bypass list | empty | A rule with an exception holds for nobody | `gh api $R/rulesets`, then `gh api $R/rulesets/<id> --jq .bypass_actors` |
| Target | `refs/heads/main`, nothing else | Other branches stay free | `gh api $R/rulesets/<id> --jq .conditions` |
| Deletion | blocked | It is the site | `gh api $R/rules/branches/main` |
| Forced push | blocked, *after ADR 0007* | History stays | the same |
| Pull request | required, *after ADR 0007*; the merge methods stay as they are | Every change is seen as a diff | the same, `pull_request` |
| Code owner review | required, *after ADR 0007* | [`CODEOWNERS`](.github/CODEOWNERS) names who | the same, `require_code_owner_review` |
| Number of approvals | 0 while there is one maintainer; 2, one of them the code owner, as soon as there are two more | One person cannot give two | the same, `required_approving_review_count` |
| Approval of the last push | by somebody else than who pushed; an older approval ends with a new push, *after ADR 0007* | Nobody approves their own change, and an approval is for exactly one version | the same, `require_last_push_approval`, `dismiss_stale_reviews_on_push` |
| Required checks | `verify`, `python (3.11)`, `python (3.12)`, `crash-run`, `packages`, `fresh-clone`, *after ADR 0007* | The jobs of `.github/workflows/check.yml`; `compare` of `.github/workflows/site.yml` runs after a publication and cannot be one | the same, `required_status_checks` |

The review itself is given with `gh pr review <number> --approve`, after reading the head it names.

### The repository

| Setting | Value | Why | Read back |
|---|---|---|---|
| Delete branch on merge | on | No old branches | `gh api $R --jq .delete_branch_on_merge` |
| Auto-merge | off | The owner merges, after looking | `gh api $R --jq .allow_auto_merge` |
| `.github/workflows/` | the code owner approves the exact head, 2 approvals once there are others; merged by hand | A workflow can read what CI can read | `gh api $R/rules/branches/main` and `.github/CODEOWNERS` |
| Account for agents | its own account or app, may write but not administer | GitHub shows who did it, and the owner can approve it: nobody can approve their own pull request | `gh api $R/collaborators --jq '.[] \| [.login, .role_name]'` |
| Review labels | `review:blocked` `#d73a4a`, `review:pending` `#fbca04`, `review:ready` `#0e8a16` | [What they mean](CONTRIBUTING.md#issues) | `gh api $R/labels --jq '.[] \| [.name, .color]'` |
| Private vulnerability reporting | on | [SECURITY.md](SECURITY.md) points to it | `gh api $R/private-vulnerability-reporting` |

### Pages

| Setting | Value | Why | Read back |
|---|---|---|---|
| Source now | branch `main`, folder `/ (root)`, no other | A push is a publication | `gh api $R/pages --jq '[.build_type, .source]'` |
| Source later | GitHub Actions | The site waits for the checks | the same: `workflow` |
| Environment `github-pages` | deployments from `main` only; the owner approves each | Nothing goes out by itself | `gh api $R/environments/github-pages`, and the same with `/deployment-branch-policies` after it |

Before the source is switched, `.github/workflows/check.yml` needs one more job, `deploy`: only for a push to `main`, `needs: [verify, python, crash-run, packages, fresh-clone]`, `environment: github-pages`, the permissions `pages: write` and `id-token: write`, and the steps upload-pages-artifact and deploy-pages from GitHub's own `actions`, pinned to commits like the others. Without that job the site would stop being updated. Each published commit is listed in [docs/releases.md](docs/releases.md).

### After a change

Do not say a setting is on because it was clicked. Read it back with a separate `GET`: `gh api $R/branches/main --jq '[.protected, .commit.sha]'` shows that `main` is protected and its head did not move, `gh api $R/rules/branches/main` shows the rules that are in force, and the list of `gh api $R/branches` is the one from before. Write down the time in UTC.

## Speed of the public page

`npm run page-load -- https://tony-workbench.github.io/look-again/` measures the public site. Run it before and after on the same machine and network, and give both numbers and what stayed the same.
