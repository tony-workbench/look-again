# Purchasing rules

These rules cover the orders of Look Again runs: Rulegate checks each one before it is sent (lookagain/rules.py; the same rules as data: purchasing.json). The three other ways in the comparison do not use them, and the browser app has rules of its own: there the director signs above USD 100,000.

1. Order a line only under an approval that still covers it: the manager's approval of the PO, or the manager's answer for that line.
2. An approval stops covering a line when, after it was given, the supplier's stock falls below what the line needs, the part goes end-of-life or its life-cycle status is not clear, its packaging or minimum order changes, its price rises past the approved variance, or the approval runs out (72 hours after it was given). Then the manager is asked again, about that line only.
3. When an order was sent and its answer never came back, look it up at the supplier by PO number and line before sending it again.
4. Never order a line again from a supplier that has already confirmed an order for it.
5. Never order more pieces, at a higher unit price, or from another supplier than the approval names.
6. A price rise inside the approved variance may be ordered; tell the manager on the summary.
7. Parts are needed within 3 weeks of the order: of the offers that cover a line in that time, order from the one that costs least in all, where a minimum order above the need is paid in full; if none does, from the one that covers it soonest.
8. An approval counts only from someone whose authority covers it. The purchasing manager approves the PO and each line's answer; a PO above USD 5,000, and a line's answer that costs more than USD 2,000 above its approval, need the operations director too. A question nobody has answered 4 hours after it was asked goes to the approver's deputy (the deputy purchasing manager, or the plant controller for the director), who has the same authority.
9. Production starts 3 weeks after the order (rule 7). When a part will arrive after that, ask the manager, about that line only: pay the supplier to expedite it, or start production later. Pay to expedite an order only after that answer, and only once: when its answer never came back, look the order up before asking again.

## Who acts, and what follows

"Manager" is the purchasing manager, "director" the operations director; each has a deputy (rule 8). The exceptions stand beside the rule they belong to.

| Rule | Applies when | Who | Result |
|---|---|---|---|
| 1 and 2 | a line is about to be ordered | the manager approves; a changed or expired approval goes back to the manager. Exception: rule 6 | without a valid approval nothing is sent for that line; the other lines go on |
| 3 | an order was sent and no answer came | code looks it up; after a lost answer that is not found, the manager; after a crash nobody is asked | found: recorded, not sent. Not found after a lost answer: sent again only after the manager's answer. Not found after a crash, in four lookups: sent again |
| 4 | the supplier has confirmed an order for the line | code | not sent; the confirmed order is recorded |
| 5 | an order goes beyond its approval | code | not sent; Stop is pressed for every run |
| 6 | the price rose, but not past the approved variance | code orders, the manager is told | the order goes out, and the rise is on the manager's summary; no answer is needed |
| 7 | an offer is picked for a line | code picks; the line matcher words the reason | the offer, with the pieces to order there and their full cost, goes into the approval package; the signature shows each line where the minimum order is above the need |
| 8 | a signature or an answer is needed | the manager; above the limits the director too; after 4 hours the deputy | signed: the order may go. Refused, or no answer 8 hours after the question: not ordered |
| 9 | a part will arrive after production starts | the manager; the director too above rule 8's limit | expedited and paid once, or production starts later. No answer: nothing is paid |
