# Background: the plant, the purchasing flow, and why it is built this way

The README says what Look Again does and how to run it; docs/how-it-works.md has the detail behind each claim. This page is the background: which plant, how its buying works, and what the design answers.

Every claim and number here comes from a public source (listed in section 6), from a result the project ran itself, or is marked as a simulation setting.

---

## 1. Which plant, and why

### 1.1 The chosen plant

A mid-sized e-bike assembly plant. It is a composite (not one real plant), and every borrowed piece has a source:

- **The approval flow** follows what Serial 1 Cycle Company has made public (a Precoro customer case study): a department head approves every purchase order; higher amounts go on to the chief financial and operations officer and the CEO; finally the finance manager approves, and then the supply chain department sends it to the supplier. The case study gives no amount thresholds. Serial 1 is an e-bike company spun out of Harley-Davidson.
- **The part-swap rules** follow the German bicycle industry's component replacement guideline (ZIV/VSF/BIV, 2018): for parts such as batteries, motors, controllers, displays and chargers, switching to another model needs approval from the bike maker or the system supplier.
- **Lead times, tariffs, and line stoppages from missing parts** follow industry reporting (section 1.3).
- **One order of 161 lines, crashing at line 123**: this is the project scenario (resume from line 123, not from line 1). It is not data from any plant.
- **How many parts a bike has**: BIKE magazin reports that an e-bike has about 30 components and about 2,000 parts.

Why a composite: we did not find any single company that has made public its full purchasing flow, its order line counts and its incident records together.

### 1.2 Why e-bikes, and not the other four

| Candidate | Public purchasing flow | Evidence of stockouts, price rises, duplicates | Rules for part swaps? | Recognizable in 3D? | Verdict |
|---|---|---|---|---|---|
| E-bikes | Yes: the Serial 1 case (manual, email, spreadsheets; waiting for approval "sometimes took several days") | A 2021 report says lead times stretched from 45–60 days to 300–540 days, and Marin's Aaron Abrams said big brands placed extra orders in parallel (BRAIN 2021); Shimano paused committing delivery dates for some electronic shifting and e-assist products (Escape Collective 2026-11-19); Rose has 45,000 bikes waiting for missing parts (Cycling Industry News); Rad Power Bikes' largest unpaid debt is about $8.3 million owed to US Customs (GeekWire 2025) | Yes: the ZIV/VSF/BIV guideline | Yes | **Chosen** |
| Office chairs | Partial: the Steelcase annual report gives lead times for made-to-order products | A foam shortage stopped production at Wesley Hall for a week (2021-03-29 to 04-02, Woodworking Network); a 25% Section 232 tariff on some upholstered furniture (White House 2025-09-29) | No public rules found | Yes | Thin evidence on duplicate orders and substitute parts |
| Coffee machines | Partial: the Decent Espresso blog publishes part numbers and small-part quantities | The Decent blog says one bad part held up a batch of machines; tariffs affect coffee gear imports (FreshCup) | Not found | Partly | Big makers mostly outsource; no bill of materials at this scale |
| Washing machines | Partial: the Whirlpool annual report mentions single-source parts | The CFO said shortages were handled with very manual processes (Fortune 2021); the Q3 2025 earnings call discussed tariff costs | Not found | The parts inside are not recognizable | The evidence comes from giants, which have their own ERP and are not buyers of this kind of tool |
| Drones | Has compliance processes: FCC Covered List, Blue UAS (DIU), Section 232 tariffs (White House 2026-08) | No duplicate-order incidents found | Yes, strict | Yes | Heavy defense and compliance focus |

Why the earlier circuit-board version was dropped: a circuit board in 3D was hard to read, so the scenario moved to parts people recognize.

### 1.3 How real this step is: waiting, duplicates, change, stoppage

- **Waiting**: Serial 1 used to wait for managers' approval emails "sometimes for several days" (Precoro case study).
- **Duplicates**: the same case study says the manual process often led to duplicate payments and miscommunication. In an industry benchmark, duplicate or erroneous payments are 0.8–2% of payments **by count**, median 1.5%, from a sample of 1,686 organizations (APQC, via a 2023 Oversight white paper).
- **Change**: before the pandemic, part lead times were 30–120 days (Evil Bikes CEO Jason Moeschler, Escape Collective 2026-08-13). A 2021 report says they stretched to 300–540 days (BRAIN 2021). Bikes assembled in the US mostly order parts from factories in Asia, "often on 90-day lead times" (BRAIN 2025-02-03). Tariffs: GeekWire cites PeopleForBikes as saying about 11% rose to 20–55%; PeopleForBikes itself writes that tariffs on China-made e-bikes rose from 0 to 45–55%. So between approval and the actual order, price, stock and lead time can all change.
- **Stoppage**: Rose has 45,000 bikes waiting for missing parts (Cycling Industry News).
- **Unknown**: there is no public figure for how many times a year a plant's purchasing flow is interrupted, or what each interruption costs. We write this as "to be measured in the pilot".

---

## 2. An on-site engineer walks through it: this plant's purchasing flow

The AI takes over the whole flow below. The recorded runs cover "picking the work back up after a break" inside step 4.

| Step | Who, where | Where it hurts (evidence) | What the AI does |
|---|---|---|---|
| 1 Production plan to requisition | The planner opens a requisition | Manual spreadsheets and email (Serial 1) | Reads in the batch order; each line carries an approved price, an acceptable price rise, and an approved second supplier |
| 2 Approval | Department head; high amounts go to the CFOO/CEO; finally the finance manager (Serial 1) | Waiting days for emails (Serial 1) | One approval receipt per line (approved price, price-rise cap, who approved). Only an option the manager personally clicked on the card counts |
| 3 One more look before ordering | The buyer checks price, stock and lead time | Lead times of 300–540 days (BRAIN 2021); Shimano paused delivery commitments (Escape Collective) | Rereads supplier data before ordering each line; sends it as is if it is inside the approval; only a line that goes outside goes back with a question |
| 4 Send orders (**the recorded runs interrupt this step**) | The supply chain department sends to the supplier (Serial 1) | Duplicate payments (Serial 1); big brands placed extra orders in parallel (BRAIN 2021) | A fixed ID per line; writes "started" before sending; after a crash, checks first and then fills in; if the order is found, it is not resent |
| 5 Supplier confirmation | The supplier sends back a confirmation | The cXML implementation guide says suppliers must recognize duplicate orders by orderID; the cXML spec requires payloadID to stay the same on retries; EDI 850 carries the PO number in the BEG segment | Sorts and deduplicates by order number and line number; late arrivals are put in their place; nothing is deleted and fetched again |
| 6 Switch parts on a stockout | The buyer looks for substitutes | Swapping batteries, motors or displays needs approval from the bike maker or the system supplier (ZIV/VSF/BIV) | The card shows only second suppliers on the approved list; batteries not on the list are not ordered |
| 7 Supplier mail | Quotes, bank account changes, attachments | Business email compromise: the FBI IC3 2024 report has 21,442 complaints and losses of $2,770,151,146 | A change of payment account is the classic fraud signal, so Look Again never acts on mail: words in mail and confirmations are treated only as data, and the model has no ordering tool |
| 8 Receiving and line start | Warehouse, line lead | Rose has 45,000 bikes waiting for parts | The progress bar on the step-by-step page: of 500 bikes, how many have every part ordered and in stock |
| 9 Invoice and payment | Finance | Duplicate payments (Serial 1) | Not done: the AI does not pay and does not change supplier master data. It only hands each line's order record to finance for reconciliation |

---

## 3. Three needs: back end, safety, people on the line

### 3.1 Back end: picks up after a break, no money mistakes, little model use

- Dapr Workflow (Diagrid) remembers which step it reached. After a crash, the same instance carries on from line 123. The 411 steps completed before the crash are replayed as they were and are not executed again.
- A fixed ID per line. Before ordering, "started" is written in the graph. After a restart, a line found as "started, no result" is first looked up at the supplier by PO number and customer reference; if the order is found, the record is completed.
- An approval receipt per line. Only lines beyond the price-rise cap are asked about again. A stockout can be split to a pre-approved second supplier.
- Audit: Neo4j (Relate) links orders, lines, receipts, suppliers and confirmations into one graph. The red-line counts are computed once in Python and once in Cypher, and the two must match.
- The model does only three things: match bill-of-materials lines, write question cards, and read irregular confirmations. Sorting and deduplicating, looking up orders and completing records use no model.

### 3.2 Safety

A buyer that can spend money needs a way to stop it at once, limits it cannot cross on its own, and a record that shows if part of it was changed. `docs/how-it-works.md` section 7 has the detail. What the code does:

- **The model has no tools.** It can only match lines, write cards and read confirmations; it cannot order or pay (`lookagain/model.py`). Words in mail and confirmations are data, never instructions (`activities.reconcile`).
- **One Stop switch.** The file `runs/STOP`, the Stop buttons (live run page and phone inbox) and `python -m lookagain.safety stop` all set it. While it exists, every order and every model call of a Look Again run waits, and the run carries on in the same workflow instance after Resume.
- **Five breakers**, checked before the call that would cross them: `outside_approval`, `spend`, `order_rate`, `supplier_errors` and `tokens`. A trip sets the Stop switch and writes a record of what, why and which line.
- **Approvals that say exactly what they allow.** Each approval names the supplier, the pieces and the highest unit price, and expires after 72 hours (scaled like the manager's timers). Every send is checked against it; an expired approval sends the line back to the manager.
- **Check before retrying.** Orders marked "started, no result" are looked up first and completed, not resent. The card shows only second suppliers on the approved list (`graph.Q_ALTERNATES`), and only the manager's answer on the card counts. An order over $5,000 in total needs a director's approval (5,000 is a simulation setting).
- **A hash-chained trace** that shows an edited, removed or cut-off record, and `python -m lookagain.replay <run>`, which checks a run from its trace alone.
- **A phone inbox protected by a key**: the manager answers open questions from a phone, and a web page on another site cannot press Stop or answer for them.
- **Blind exam sets for the model**: sets written and labelled by separate agents, run once on code that is not changed for them (`exams/README.md`).

### 3.3 People on the line can understand it

- Who reads it: planners, buyers, managers, line leads.
- It uses part names ("battery pack", "tire"), in English only.
- One picture of the bike, one flow of six steps, one headline per step, and three colours. Each step says what the run is doing, where it picked up after the break, and how many seconds it lost.
- A progress bar under the picture: parts ordered of 161, and bikes that can be built of 500.
- Manager card: asks only about the line that changed, and offers only a few options.

---

## 4. How to sell it, and how to make the plant trust it

- **Who decides**: the head of operations or supply chain uses it, the CFO controls the money, and the IT security review signs it off.
- **Pilot**: step one is shadow mode. It is read-only, runs alongside the existing process, and works out "how many fewer resent orders and how many fewer hours of waiting if it had been used". It places no orders. Step two places real orders on one bike model, with a low limit.
- **What the IT security review wants to see**: a permission list (read requisitions, send purchase orders, no payments), on-premises deployment (self-hosted Dapr), audit records, and a hash-chained trace that can be checked on its own.
- **How to roll back if something goes wrong**: each line lists the order the AI sent and its ID; the supplier cancels by ID.
- **The math (all measured in the pilot, no made-up numbers)**: hours spent waiting for approval, how many times managers are interrupted, number of duplicate orders, days of line stoppage from missing parts, money overpaid, model tokens.
- **Objections**:
  - "The ERP already has approvals" → SAP approves at the header level, and changing an order may send it through approval again. Oracle EBS sends the whole order back for reapproval when a change goes past the amount tolerance. D365 "Request change" sends the order back to draft, and whether it is reapproved depends on the rules. PeopleSoft can trigger whole-order or line-level reapproval depending on which field changed, but changes that come from supplier confirmations are approved automatically by default. We ask again line by line when the supplier side changes, and do not bother anyone about what did not change.
  - "What if the AI orders things it should not?" → The model has no ordering tool; every order goes through the guard and the receipt; shadow mode comes first.
  - "Will a crash cause duplicate orders?" → That is exactly what the recorded runs show; the red lines on the scoreboard are 0.

---

## 5. What is different from others (crediting prior work first)

- **Kiran Prakash, martinfowler.com (2026-11-10, Long-horizon agents and durable execution)**: already covers rereading the facts before an action that is hard to undo, letting the approved price rise by up to 5%, and using the PO number as the idempotency key. "Approvals should have an expiry date" is only discussed in the text; the sample code does not implement it. Its example restocks only one part number at a time. Credited in docs/run-it.md (Prior work and what is new).
- **Keystone (GitHub, YajatGupta07; construction procurement)**: the closest project. After a crash it looks a sent action up in the real service before resending (no idempotency key needed), and it voids an approval when a record it depends on changed. Look Again does not claim either idea; see docs/prior-art.md for what differs.
- **ERP**: see section 4.
- **AI procurement companies**: we only read TechCrunch's coverage of Didero (2026-02-12) and Lio (2026-03-05); neither mentions crash recovery. We did not read about other companies, so we draw no conclusion about them.
- **The one point we can claim**: when an approved 161-line order crashes midway, only the line that went outside its approval is asked about again (and it can be split to a pre-approved second supplier); the rest are sent as approved, with no duplicates. And we score this in the same crash against "rerun from scratch", "just continue" and "reapprove the whole order", model use included. "Check before sending" and "reread the facts" on their own are existing practice; we do not claim to have invented them.

---

## 6. Sources

| Used for | Source | Publisher, date | URL |
|---|---|---|---|
| Approval flow, waiting for approval, duplicate payments | Serial 1 Cycle Company customer case study | Precoro, 2022-09-19 | https://precoro.com/blog/serial-1-case-study/ |
| 300–540-day lead times; big brands placing extra orders | Broken chain: small and new brands hard hit by long component lead times | Bicycle Retailer and Industry News, 2021-03-07 | https://www.bicycleretailer.com/international/2021/03/07/broken-chain-small-and-new-brands-hard-hit-long-component-lead-times |
| "often on 90-day lead times" | A red herring? Low-cost labor is important to bike makers… (Steve Frothingham) | Bicycle Retailer and Industry News, 2025-02-03 | https://www.bicycleretailer.com/opinion-analysis/2025/01/27/low-cost-labor-red-herring-or-elephant-room-when-it-comes-bike-making |
| 30–120 days before the pandemic (Jason Moeschler) | The bike industry's inventory problem | Escape Collective, 2026-08-13 | https://escapecollective.com/bike-industrys-inventory-problem/ |
| Shimano paused delivery commitments | The global circuit board shortage has reached the bike industry (Suvi Loponen) | Escape Collective, 2026-11-19 | https://escapecollective.com/the-global-circuit-board-shortage-has-reached-the-bike-industry/ |
| Rose: 45,000 bikes waiting for parts | Rose Bikes bike stockpile hits 45,000 on missing parts holdup | Cycling Industry News | https://cyclingindustry.news/rose-bikes-bike-stockpile-hits-45000-on-missing-parts-holdup |
| Rad Power owes US Customs about $8.3 million; tariffs from about 11% to 20–55% | Rad Power Bikes' biggest unpaid bill is $8.3M to U.S. Customs | GeekWire, 2025 | https://www.geekwire.com/2025/rad-power-bikes-biggest-unpaid-bill-is-8-3m-to-u-s-customs-as-tariffs-squeeze-the-industry/ |
| Tariffs on China-made e-bikes from 0 to 45–55% | Bike industry update on tariffs 2025 | PeopleForBikes, 2025 | https://www.peopleforbikes.org/news/bike-industry-update-on-tariffs-2025 |
| Part swaps need approval | Leitfaden Bauteiletausch E-Bike 25 (English version) | ZIV/VSF/BIV, 2018-05-08 | https://contao4.stevensbikes.de/files/misc/Tauschteile-Pedelecs/Leitfaden_Bauteiletausch_E-Bike_25_Stand-08-05-2018_EN.pdf |
| About 30 components, about 2,000 parts | Kick-off for the bike project Europe | BIKE magazin, 2022-07-01 | https://www.bike-magazin.de/en/kick-off-for-the-bike-project-europe/ |
| Business email compromise: 21,442 complaints, $2,770,151,146 | 2024 Internet Crime Report | FBI IC3, 2025 | https://www.ic3.gov/AnnualReport/Reports/2024_IC3Report.pdf |
| Duplicate or erroneous payments 0.8–2% (by count), median 1.5%, 1,686 organizations | APQC benchmark, via Disarming Risk in AP | APQC; Oversight, 2023 | https://www.apqc.org/resources/benchmarking/open-standards-benchmarking/measures/percentage-total-annual-number ; https://www.oversight.com/hubfs/assets/Resources/Whitepapers-and-Guides/Disarming-Risk-in-AP-2023.pdf |
| cXML deduplicates by orderID; payloadID stays the same | cXML Order Request guide | PunchOut Commerce | https://punchoutcommerce.com/guides/transactions/cxml-order-request |
| Prior work: reread the facts, 5%, PO number as idempotency key, approval expiry | Long-horizon agents and durable execution (Kiran Prakash) | martinfowler.com, 2026-11-10 | https://martinfowler.com/articles/durable-execution-agents.html |
| Prior work: construction procurement agent | Keystone | GitHub (YajatGupta07) | https://github.com/YajatGupta07/Keystone |
| SAP header-level approval | Releasing purchasing documents | SAP Learning | https://learning.sap.com/courses/purchasing-in-sap-s-4hana/releasing-purchasing-documents |
| D365 sends changed orders back to draft | Purchase order approval and confirmation | Microsoft Learn | https://learn.microsoft.com/en-us/dynamics365/supply-chain/procurement/purchase-order-approval-confirmation |
| PeopleSoft reapproval by field | Establishing change options and approval rules | Oracle (PeopleSoft 9.2) | https://docs.oracle.com/en/applications/peoplesoft/financials-and-supply-chain-management/9.2.056/peoplesoft-purchasing/establishing-change-options-approval-rules.html |
| Oracle EBS reapproval past the tolerance | Oracle E-Business Suite procurement, what's new | Oracle | https://docs.oracle.com/en/applications/e-business-suite/readiness/procurement/12.2/whats-new/ebs-proc-wn-f40460.htm |
| AI procurement companies | Didero lands $30M… | TechCrunch, 2026-02-12 | https://techcrunch.com/2026/02/12/didero-lands-30m-to-put-manufacturing-procurement-on-agentic-autopilot/ |
| AI procurement companies | Lio AI Series A… | TechCrunch, 2026-03-05 | https://techcrunch.com/2026/03/05/lio-ai-series-a-a16z-30m-raise-automate-enterprise-procurement/ |
| Office chairs: made-to-order lead times | Steelcase 10-K (fiscal year 2025) | SEC | https://www.sec.gov/Archives/edgar/data/1050825/000105082525000069/scs-20250228.htm |
| Office chairs: Wesley Hall stopped production for a week | Luxury furniture maker Wesley Hall suspends production due to foam | Woodworking Network, 2021 | https://www.woodworkingnetwork.com/news/woodworking-industry-news/luxury-furniture-maker-wesley-hall-suspends-production-due-foam |
| Office chairs: Section 232 tariff on upholstered furniture | Fact sheet on timber, lumber and derivative products | White House, 2025-09-29 | https://www.whitehouse.gov/fact-sheets/2025/09/fact-sheet-president-donald-j-trump-addresses-the-threat-to-national-security-from-imports-of-timber-lumber-and-their-derivative-products/ |
| Coffee machines: Decent part numbers | Guest blog from the head beancounter | Decent Espresso | https://decentespresso.com/blog/guest_blog_from_the_head_beancounter |
| Coffee machines: Decent held up by a part | Daily little challenges | Decent Espresso | https://decentespresso.com/blog/daily_little_challenges |
| Coffee machines: tariffs | Coffee goods in limbo as tariffs impact gear manufacturers | FreshCup | https://www.freshcup.com/coffee-goods-in-limbo-as-tariffs-impact-gear-manufacturers/ |
| Washing machines: single source | Whirlpool 10-K (2024) | SEC | https://www.sec.gov/Archives/edgar/data/0000106640/000010664025000011/whr-20241231.htm |
| Washing machines: manual processes | Whirlpool's CFO on navigating challenges… | Fortune, 2021-09-14 | https://fortune.com/2021/09/14/whirpools-cfo-on-navigating-challenges-facing-the-manufacturing-industry/ |
| Washing machines: tariffs | Q3 2025 earnings call transcript | Whirlpool, 2025-10-28 | https://s202.q4cdn.com/229739679/files/doc_financials/2025/q3/CORRECTED-TRANSCRIPT_-Whirlpool-Corp-WHR-US-Q3-2025-Earnings-Call-28-October-2025-8_00-AM-ET-1.pdf |
| Drones: FCC list | FCC notice | FCC | https://docs.fcc.gov/public/attachments/DOC-416839A1.txt |
| Drones: Section 232 tariffs | Adjusting imports of unmanned aircraft systems… | White House, 2026-08 | https://www.whitehouse.gov/presidential-actions/2026/08/adjusting-imports-of-unmanned-aircraft-systems-and-unmanned-aircraft-systems-components-into-the-united-states/ |
| Drones: Blue UAS | DIU seeking recognized assessors… | DIU | https://www.diu.mil/latest/diu-seeking-recognized-assessors-to-support-blue-uas-ndaa-compliance |
