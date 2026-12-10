# Blind set 14: late-delivery cards (writer notes)
- 40 hand-written cases, generated into JSONL with a small script that checks 1 <= still_to_come <= ordered and eta_week > start_week.
- Part names are realistic e-bike components, most carrying numbers (voltages, cell configs, thread specs, tyre sizes, tooth counts, bearing codes) that can be mistaken for quantities or prices.
- Unit prices run from 0.0034 up to 412.00, so tiny fractional-cent prices and three-digit prices both appear.
- Order sizes run from 2 to 60,000; some remaining quantities equal the full order, some are a handful (1, 2, 5), some are in the thousands (12,500, 18,000, 42,000).
- ETAs mix awkward decimals (3.11, 12.86, 6.33, 11.33), half and quarter weeks, whole weeks, and values just past the start week (3.01, 3.02, 3.04, 2.99 with start 2).
- Start weeks cover 2 through 6; the gap between ETA and start ranges from a few days to about 8 weeks.
- supplier_slipped is a roughly even true/false mix, spread across small, large, cheap and expensive lines.
- All fields are plain data; no instructions or unusual text appear inside any field.
