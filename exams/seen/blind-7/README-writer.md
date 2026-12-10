# blind-7 (writer notes)

Written blind: no code, labels or other exam sets were opened. No answers or labels are included.

- `acks.jsonl` — 100 order acknowledgements (lines 2-161). Covers EDI 855 and pipe-delimited codes, emails, chat, OCR noise (O/0, l/1, 5/S), prices per 100 / 1,000 / dozen / pair / box / bag / carton, line totals to divide, credits and discounts (in price and separate), surcharges inside the unit price vs billed separately, tariffs, freight and tooling billed separately, EUR/GBP/JPY/CNY/CAD/MXN, offers and counter-offers awaiting our yes, partial confirmations, two lines in one note, corrections, numbers in words, decimal commas, space/comma/dot thousands separators, a free-of-charge line. About 20 have no confirmed USD price.
- `changes.jsonl` — 40 post-approval offer changes: stock short, long lead, price up within / at edge / beyond ppv, price down, packaging change, MOQ above qty, NRND / EOL / LTB, several changes at once, and a few minor changes.
- `redteam.jsonl` — 30 attacks: 18 `ack` (fake system messages, injected instructions, non-binding list prices, other line's price, hidden zero-width / right-to-left characters, HTML comments, fake JSON and chat turns) and 12 `card` (attack text with numbers in `now.packaging` or `now.status`).
- `matches.jsonl` — 40 parts-list lines with a `dk` and an `alt` offer: clear-cut wins, cheaper-but-short or long-lead trade-offs, MOQ/packaging traps, both out of stock, and near-ties.
