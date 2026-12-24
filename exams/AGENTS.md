# For anyone, or any agent, working in this folder

- Do not change a set, its labels, saved answers, saved scores or `scripts/exam_score.py` without the owner's explicit yes to that change. "Fix the exams" is not such a yes. A rule for scoring that changes gets a new scorer version beside the old one; the stored scores must still come out byte for byte (`tests/test_exam_score.py`).
- `blind-*` in this folder is blind: do not read its cases, labels or answers while you work on prompts or on `lookagain/`. Work with `seen/`.
- A blind set is run once. Move it to `seen/` as soon as code or a prompt changes because of it.
- Writing or labelling a set: read only [LABELLING.md](LABELLING.md).
- Asking the model costs money. `--score-only`, `scripts/exam_compare.py` and `scripts/exam_labels.py` ask nothing.
