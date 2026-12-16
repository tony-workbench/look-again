#!/usr/bin/env bash
# Check everything this repository claims, from the committed files alone: no accounts, no running
# services, no keys. Run it from a checkout with the requirements installed (see the README).
#   scripts/verify.sh            # about two minutes; ends with ALL CHECKS PASSED (N)
set -uo pipefail   # no -e: a failed check is counted and the next one still runs
cd "$(dirname "$0")/.." || exit 1
passed=0 failed=0
check() {   # check "what" command...
  local what="$1"; shift
  if out="$("$@" 2>&1)"; then echo "PASS  $what"; passed=$((passed + 1))
  else echo "FAIL  $what"; echo "$out" | tail -15 | sed 's/^/      /'; failed=$((failed + 1)); fi
}
fails() { ! "$@"; }   # the command must exit non-zero

check "tests (no services, no keys)" python -m pytest -q tests -p no:cacheprovider
for r in s0-look_again s0-l9; do
  check "replay $r against its trace, Nasiko's saved copy and the supplier's orders" \
    python -m lookagain.replay "$r" --nasiko-saved --supplier-saved
done
check "the plain resume fails the same check (the display order twice)" fails python -m lookagain.replay s0-plain --supplier-saved
check "every try to cheat the gate is stopped and every try to mislead the model is caught" python -m lookagain.attacks
check "nothing went out while Stop was on in any recorded run" python -m lookagain.stops
check "without lookup-before-resend the recorded line 123 is allowed again" python -c '
from lookagain import whatif
f = whatif.flipped("s0-look_again", "lookup-before-resend")
assert [(x["line"], x["now"]) for x in f["flips"]] == [(123, "allow")], f["flips"]'
check "every packed break_it and recovery-1 run checks out from its records (the two the exam failed fail)" bash -c '
  t=$(mktemp -d); trap "rm -rf $t" EXIT; for f in records/*.tar.gz; do tar xzf "$f" -C "$t"; done
  failed=""; for d in "$t"/runs/*; do r=$(basename "$d")
    LA_RUNS_DIR="$t/runs" python -m lookagain.replay "$r" --nasiko-saved >/dev/null || failed="$failed $r"; done
  test "$failed" = " rec-r1-23 rec-r1-33"'
check "the exam scores come from the saved answers with the current scorer" bash -c '
  for d in exams/blind-* exams/seen/blind-*; do python scripts/exam.py "$d" --score-only --model gemini-4-hydrogen >/dev/null || exit 1; done
  git diff --quiet -- exams 2>/dev/null || ! git rev-parse 2>/dev/null'
if command -v node >/dev/null; then
  check "the demo scripts parse" bash -c 'for f in demo/*.js web/static/*.js scripts/*.js; do node --check "$f" || exit 1; done'
fi

echo
if [ "$failed" -eq 0 ]; then echo "ALL CHECKS PASSED ($passed)"; else echo "$failed FAILED, $passed passed"; exit 1; fi
