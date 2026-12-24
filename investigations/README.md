# Investigations

What went wrong with the project's own checks and tools, why, and what was done. Crashes and faults of a run are in [docs/cracks.md](../docs/cracks.md).

- [ci.md](ci.md): checks that failed, or passed without checking.

A larger question gets a folder, `<topic>-<date>/`, with a `README.md`: the question, what is so today (file and line, or command and result), the risks, a recommendation, and how to tell that it worked. Measurements go beside it as JSON with `time` (UTC), `commit`, `machine`, `command`, `result` and `not_covered`; what was seen on the public site and what was seen locally are separate files. An investigation changes nothing: no setting, no switch, no rerun. It says what was measured, what was read and what is concluded.

One entry has: what was seen, the cause, the fix, and how it shows up if it comes back. Logs stay out; name the command that makes them.
