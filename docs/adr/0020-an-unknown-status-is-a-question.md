# An unknown status is a question

Status: in force, but who reads the text is decided anew in [0021](0021-the-model-reads-what-a-status-says.md). Decided by the project. Written down 2026-12-22.

**Question.** Suppliers write a part's life-cycle status in their own words. Which ones let an approved line go out without asking?

**Decision.** Only a plain normal one, such as "Active", and "not recommended for new designs". A part that ends, an empty field and any wording code does not know go back to the manager under rule 2.

**Why.** Code knew two words for the end of a part and took every other text for normal, so a part that was no longer made could be ordered silently. A needless question costs a look; a silent order of the wrong part costs money. A part not recommended for new designs is still made and still fits this build, so it is ordered, but every card for the line shows the status.

**What follows.** Some lines are asked about that are fine. A new normal word is added in `lookagain/lifecycle.py`, with a test. The rest of a status field never reaches a card or a model.
