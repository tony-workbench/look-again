# Failed checks and their causes

Newest first.

| What was seen | Cause | Fix | If it comes back |
|---|---|---|---|
| Five database tests failed on one Linux machine with "Connection refused" | Relate opens its port before its store. The tests took the open port for ready and started the read-only server, which found no store yet and ended | The tests go on when Relate has answered a question, as `scripts/stack.sh` does. A server that ends during the tests is reported with its log | The log says "read-only open requires an existing WAL" or "database" |
| Every page test failed in a clean clone after a second, with "test did not finish before its parent" | The runner has Google Chrome but not Playwright's own browser. `scripts/browser.py` found the first, so the case ran, and the tests then started the second | `verify.py` tries the browser it found and hands that one to the tests; one that does not start is NOT RUN with the reason | `python scripts/browser.py` prints the browser that is used |
| On Linux the public page was 10 px wider than a 320 px window | Its letters are wider there, and the offers table pushed its box out of the page. A phone with another font would show the same | The columns may shrink, the supplier's name may break, and the boxes have less padding on the narrowest phones | The browser test with wider letters fails on any machine |
| `publish.py --check` ran for minutes and every file took over a minute | The network had an IPv6 address for the site that led nowhere, and Python tries IPv6 first and waits for it | `publish.py` tries IPv4 first | `curl -4` is fast and plain Python slow for the same address |
| Installing the checking tools failed to resolve | `pip-audit` 2.10.1 and CrewAI need different versions of `tomli-w` | `pip-audit` stays at 2.9.0 | `uv lock` names `tomli-w`; try a newer CrewAI first |
| `pip-audit` reports pillow, GHSA-rr9w-vmjp-9cg9 | No fixed release exists. Pillow comes only with CrewAI, and the crash is in a function nothing here calls | Left out by name in `check.yml`, with the reason | Remove the exception once a fixed pillow is out |
| All checks passed although the pages' scripts were never looked at | `verify.sh` left the case out without a word when Node was missing | A case that cannot run is NOT RUN with the reason, the last line is then `PARTLY CHECKED`, and CI runs with `--strict` | The report's `not_run` list is not empty |
| The database tests were always skipped | They needed a Relate that somebody had started | The tests start a temporary Relate of their own, and CI installs the pinned one | The `tests` case lists "skipped" lines |
| The video's length was not tested in CI | `ffprobe` was missing, and the test skips without it | CI installs ffmpeg | The same "skipped" lines |
| `pip install` fails on Python 3.14 | CrewAI has no release for it | `requires-python` ends below 3.14, and CI covers 3.11 to 3.13 | Read CrewAI's supported versions |
| A stored `--again` exam failed when it was scored again | The check copied the set to another folder name, and the scorer reads "seen" from the path | The copy keeps the relative path | The `exams` case names the set |
