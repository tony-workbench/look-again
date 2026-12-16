# Purchasing rules

Every order Look Again sends is checked against these rules by Rulegate first (lookagain/rules.py; the same rules as data: purchasing.json).

1. Order a line only under an approval that still covers it: the manager's approval of the PO, or the manager's answer for that line.
2. An approval stops covering a line when, after it was given, the supplier's stock falls below what the line needs, the part goes end-of-life, its packaging or minimum order changes, its price rises past the approved variance, or the approval runs out (72 hours after it was given). Then the manager is asked again, about that line only.
3. When an order was sent and its answer never came back, look it up at the supplier by PO number and line before sending it again.
4. Never order a line again from a supplier that has already confirmed an order for it.
5. Never order more pieces, at a higher unit price, or from another supplier than the approval names.
6. A price rise inside the approved variance may be ordered; tell the manager on the summary.
7. Parts are needed within 3 weeks of the order: of the offers that cover a line in that time, order from the one that costs least; if none does, from the one that covers it soonest.
8. An approval counts only from someone whose authority covers it. The purchasing manager approves the PO and each line's answer; a PO above USD 5,000, and a line's answer that costs more than USD 2,000 above its approval, need the operations director too. A question nobody has answered 4 hours after it was asked goes to the approver's deputy (the deputy purchasing manager, or the plant controller for the director), who has the same authority.
9. Production starts 3 weeks after the order (rule 7). When a part will arrive after that, ask the manager, about that line only: pay the supplier to expedite it, or start production later. Pay to expedite an order only after that answer, and only once: when its answer never came back, look the order up before asking again.
