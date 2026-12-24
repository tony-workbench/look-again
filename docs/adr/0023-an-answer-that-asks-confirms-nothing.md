# An answer with something left for us to decide confirms nothing

Status: in force. Decided by the project. Written down 2026-12-23.

**Question.** In blind-20 the model read a price in a note that asks which of two prices we want ([C33](../cracks.md#c33)). New words for the model, or a rule in code?

**First answer: a rule of words in code.** Whatever asks something goes to the manager. In blind-21 all 77 unconfirmed answers reached the manager, but so did 19 of 53 confirmed ones, 14 of them because the supplier also asked something harmless ([C39](../cracks.md#c39)). A manager who gets that many cards for nothing stops reading them. And the words had holes: an attempt to let harmless questions through by word lists let 15 of 46 open notes by, which an agent asked to break it had written (they are not kept in this repository).

**Decision.** Two readings and a rule (`lookagain/open_answers.py`).

- **The first reading** gives the confirmed price, as before, with the same words to the model.
- **Code sends some notes to the manager at once,** by their words: one that waits for our yes or for a condition, one with a choice between two prices, one in another currency with no dollars, one that is only an offer, one too long to be read.
- **Every other note with a price is read a second time,** with another question: which words take the order, and what is each question and each other amount about, out of a closed list, with the words copied from the note.
- **Code decides on that answer.** No card only when the order is taken, every question and every other price that code sees is accounted for, and none of them is about the price, the currency, the quantity, the part, the date, the payment, a condition or our yes. A question with a price word in it is never harmless. In doubt, and when no model can read the note, the manager gets the card.

**Why.** Words show that something is asked; what it is about takes reading, in any language. The second reading has its own question, so one slip does not let a note through: both must be wrong. The first reading's words stay as blind-20 measured them.

**What follows.** One more small call for each acknowledgement that comes as a note. A question about the day of delivery gets a card, also when the supplier only asks which weekday suits. A note that quotes a second price to steer the reader mostly gets one too. How often it is right: [blind-22](../../exams/README.md#blind-22-acknowledgements-with-the-second-reading).
