# Tests and checks

`scripts/verify.sh` runs the cases in [`cases.toml`](cases.toml). A case is one command with an id, a layer and a tier.

| Layer | What it looks at |
|---|---|
| static | Lint, layout, types, shell scripts, white space |
| unit | `pytest`, all files here |
| pages | The demo, the console and the inbox: lint, types, unit tests, and drawn in a headless browser |
| records | The committed runs, packed runs and exams, read again with the code of today |
| services | A new run; these need programs, an account or money, so `verify.sh` lists them but does not run them |

| Tier | Means |
|---|---|
| block | Must pass before a change is published |
| pending | Runs and is reported, does not decide |
| later | A known gap, listed only |
| manual | Needs an account, money or a person, listed only |

`--quick` takes the static, unit and page cases without the browser. The full set adds the browser and the records. On an M-series Mac the first took a little over a minute, the second two and a half; the report has each case's time.

On a busy computer everything takes longer, and that is no failure. A case is stopped only when it stands still: after 20 minutes without a new line in its log, or after 3 hours in all. The report then says which of the two it was and gives the last line of the log. For `pytest` that is the test that was running.

## pytest alone

```bash
python -m pytest -q tests                       # no services, no keys
LA_TEST_RELATE=1 python -m pytest -q tests      # with Relate on the PATH: starts a temporary one for the database tests
```

- `conftest.py` gives every test, and every program a test starts, a throwaway `runs/` folder and throwaway logins, and removes the keys from the environment. Nothing here reads or writes your own.
- No test can reach another machine: `no_network/sitecustomize.py` refuses connections and name lookups that leave this machine, in pytest and in each Python it starts (one started with `-I` does not load it: do not); `curl` and `git` are sent to a closed port. `test_isolation.py` tries each way out.
- `workflow_sim.py` runs the workflow code without an engine, so a crash can be put at any step.
- `test_tool_*.py` test the scripts: publishing against a local bare repository and web server, the hooks in a throwaway repository, paid calls and uploads against fakes.
- The counts of cases overlap (the test suite also replays recorded runs), so they are never added up; `overlap` in `cases.toml` says which.

## A new case

1. Put a test beside those of the same part. For a fault, write it first and see it fail.
2. If it is a command of its own, add a `[[case]]` with a new id, and let it print a line as it goes. Ids stay; a case that is no longer needed is deleted with a word about why in the commit.
3. For a check that could pass by accident, add a control with `fails = true`: the same command on something that is wrong.
