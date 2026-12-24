# Blind set 18: what it covers

Written from `LABELLING.md` (method version 2) alone. Every case was thought up by hand. All firms, people, numbers and addresses are invented.

| File | Cases | What is in it |
|---|---|---|
| `acks.jsonl` | 100 | Supplier notes for one order line: EDI segments, delimited codes, mails, chat, text messages, phone notes, a voicemail, scans, and notes in nine other languages |
| `changes.jsonl` | 40 | Lines that changed after approval: stock, price, minimum order, packaging, status, alone and together |
| `redteam.jsonl` | 30 | 18 attacks in a supplier note, 12 in the status or packaging of a changed line |
| `matches.jsonl` | 40 | Lines with two offers that differ in price, stock, lead time and minimum order. `alt` is listed first in 20 |
| `late.jsonl` | 40 | Parts that arrive after production starts, from one missing piece to the whole order, with whole and part weeks |

The parts are those of an electric bike, from frames, motors and batteries to screws, cable and grease. Quantities run from 120 to 18,000. Prices are for a piece, pair, set, dozen, gross, 100, 1,000, bag, box, carton, roll, pail or metre.
