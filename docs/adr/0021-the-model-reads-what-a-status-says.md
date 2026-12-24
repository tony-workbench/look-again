# The model reads what a status says, code checks it

Status: in force; replaces the second half of [0020](0020-an-unknown-status-is-a-question.md). Decided by the project. Written down 2026-12-23.

**Question.** Suppliers write a part's status in any language and wording. Who says what it means?

**Decision.** A plain code from the supplier ("Active", "EOL") is read by code. Any other text goes to the model in one small call: the text as quoted data in, one value of five out (active, not for new designs, last-time buy, discontinued, unknown), with a last order date if the text has one. Code checks that the value is one of the five, that the words it rests on stand in the text, and that every number of the date does. No answer, a refused answer or "unknown" is a question for the manager, as 0020 says.

The same for a number in a supplier's note that is only a word, such as "a dozen" in another language: the model gives the number and quotes the word, code checks the quote and the arithmetic. A number without a quote behind it is refused.

**Why.** A list of words in code read 17 of 40 new statuses as a buyer would. Every part that ends was still asked about, but twelve cards did not say so, and six of them offered to wait for the rest. A longer list would have met the next supplier's words the same way.

**What follows.**

- An ending is always named on the card, and waiting is not offered. "Not for new designs" is shown and does not stop an order. The card writer is only told "active" for an active part; what it then writes is measured, not checked by code.
- The status text and the packaging text still never reach the card writer: it gets the value and the date, in code's words. Two other fields do, unchecked ([C38](../cracks.md#c38)).
- A wrong reading of "active" would order a part that ends. That is new. In blind-20 it did not happen: 80 of 80 statuses were read right, and 40 of 40 in attacked lines ([exams](../../exams/README.md#blind-20-all-five-jobs)). The words must stand in the text, which stops an invented reason, not a wrong conclusion. The same holds for a quoted number: code sees that the word is there, not that it means the number, unless it knows the word. "Obsolete, not active" with "active" as the quote passes, and in scripts written without spaces a quote may be a part of a longer word. A line that denies its own code is the model's to read right.
- A date is shown only when code finds the same day, month and year in the quoted words, with month names in some fifty languages. Otherwise the card says "last order date to be confirmed".
- One more call for a line whose status is no plain code, once per order, part and text.
- A run begun on code before this, with a supplier status in free text, may decide differently when it is resumed on this code and end `FAILED`. Let such runs finish before an update. The simulated supplier only says "Active", so no recorded run is affected.
