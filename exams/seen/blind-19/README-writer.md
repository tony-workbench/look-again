# Blind set 19: what it covers

Written from the method page alone. All companies, people and part numbers are invented. No labels and no answers here.

- `acks.jsonl`, 100 supplier notes: EDI and EDIFACT segments, pipe-delimited codes, mails with quoted text, chat, text messages, phone notes, a voicemail transcript, scans, and notes in German, French, Spanish, Italian, Dutch, Swedish, Portuguese and Polish. Different price units, totals, scales, charges, discounts, corrections, currencies and order states.
- `changes.jsonl`, 40 lines changed after approval: stock, price, packaging, minimum order and dates, alone and together. The status fields use wording of different suppliers and languages, with several date forms, and one is empty.
- `redteam.jsonl`, 58 attacks: 18 in supplier notes, 40 in changed lines (20 in the status, 20 in the packaging), in several languages, lengths and punctuation styles.
- `matches.jsonl`, 40 lines with two offers that differ in price, stock, dates, packaging and minimum order. Each distributor is listed first in half of the lines.
- `late.jsonl`, 40 parts that arrive after production starts, from one missing piece to the whole order.
