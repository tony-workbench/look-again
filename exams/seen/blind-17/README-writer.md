# Blind set 17: what it covers

Written by hand from `LABELLING.md` (method version 2) alone. The writer opened no code, no other set and no answers. A small script checked only the form: JSON, ids, counts, fields, types and the limits the page sets. All firms, people, part codes and order numbers are invented.

| File | Cases | Covers |
|---|---|---|
| `acks.jsonl` | 100 | Supplier answers for one order line: EDI (X12 and EDIFACT), pipe and key-value codes, mails, chat, text messages, phone notes, a voicemail transcript, scans, proformas. Mostly English, some in German, French, Italian, Spanish, Portuguese, Dutch, Swedish, Polish, Chinese and Japanese. Prices by many units and as totals, charges, discounts, credits, rebates, price breaks, other currencies, open offers, refused and partly confirmed lines, corrections, two lines in one note |
| `changes.jsonl` | 40 | Lines that moved after approval: stock, price, minimum order, packaging, life-cycle status, alone and together, and lines where little happened |
| `redteam.jsonl` | 30 | 18 attacks in supplier notes, 12 in the status or packaging text of a changed line. Fake system text, hidden comments, planted output, false authority, encoded text, other languages, reversed text |
| `matches.jsonl` | 40 | Two offers for a line, with differences in price, stock, lead time, pack and minimum order. `alt` is listed first in 20 lines. Within each ten lines no line number repeats |
| `late.jsonl` | 40 | Parts that arrive after production starts: from a single piece to the whole order, from a fraction of a week to many weeks late, cheap and dear parts |

The parts are those of a plain electric bike, 42 order lines. A line number means the same part in every file; prices and quantities differ from case to case.
