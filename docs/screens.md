# What the pages look like, and how fast they load

There are three pages for people. Each works on a phone and on a desktop, in a light and a dark theme.

| Page | Who uses it | How to open it |
|---|---|---|
| Public page | Anyone who wants to try an order | <https://tony-workbench.github.io/look-again/demo/>, or `python -m http.server` in this folder and `/demo/` |
| Console | The person who runs the agent | `python -m lookagain.web`, then <http://127.0.0.1:8700/> |
| Phone inbox | The manager and the director | the link that the live run page shows; it ends in `/inbox` |

One question being answered is four pictures: `inbox-1-question`, `inbox-2-sending`, `inbox-3-sent`, `inbox-4-empty`. `inbox-all-kinds` has every kind of question on one page. The public page and the four console pictures with recorded runs are the real pages. The inbox and `console-live` are the real pages in front of a stand-in for the console's API, so they need no database and no model.

## Pictures

<!-- npm run screens writes from here -->
Taken on 2026-12-24 with Chromium 161.0.8219.4, headless. Page files `7abeeb796b66`, commit `d56f2bebf366 plus changes`. Pictures and film show normal motion, not reduced motion.

| Picture | State | Size | Theme |
|---|---|---|---|
| [try-first](img/screens/try-first.jpg) | Public page, the first screen after it has played | 1280 × 800 | light |
| [look-again](img/look-again.png) | The same, at the top of the README | 1280 × 720 | light |
| [try-parts](img/screens/try-parts.jpg) | Your own list, below the first screen | 1280 × 800 | light |
| [try-offers](img/screens/try-offers.jpg) | Step 2: offers read, one line open | 1280 × 800 | light |
| [try-back](img/screens/try-back.jpg) | Step 4, back after the power cut: the order was looked up, not sent again | 1280 × 800 | light |
| [try-question](img/screens/try-question.jpg) | One line changed meanwhile and waits for one answer | 1280 × 800 | light |
| [try-letters](img/screens/try-letters.jpg) | Three test letters: a clear yes goes through, a question becomes a card | 1280 × 800 | light |
| [try-done](img/screens/try-done.jpg) | Step 5: every part is in, nothing was ordered twice | 1280 × 800 | light |
| [try-phone-first](img/screens/try-phone-first.jpg) | Phone: the first screen after it has played | 390 × 844 | dark |
| [try-phone-error](img/screens/try-phone-error.jpg) | Phone: a row that cannot be read is named | 390 × 844 | dark |
| [try-phone-back](img/screens/try-phone-back.jpg) | Phone: back after the power cut | 390 × 844 | dark |
| [try-phone-question](img/screens/try-phone-question.jpg) | Phone: one question to the manager | 390 × 844 | dark |
| [try-phone-letters](img/screens/try-phone-letters.jpg) | Phone: the test letters | 390 × 844 | dark |
| [inbox-1-question](img/screens/inbox-1-question.jpg) | Phone inbox: one question | 390 × 844 | light |
| [inbox-2-sending](img/screens/inbox-2-sending.jpg) | The answer is on its way: no button can be pressed twice | 390 × 844 | light |
| [inbox-3-sent](img/screens/inbox-3-sent.jpg) | The answer arrived | 390 × 844 | light |
| [inbox-4-empty](img/screens/inbox-4-empty.jpg) | Nothing to answer | 390 × 844 | light |
| [inbox-all-kinds](img/screens/inbox-all-kinds.jpg) | Every kind of question on one page | 390 × 2300 | dark |
| [inbox-again](img/screens/inbox-again.jpg) | The whole order again: the lines that changed, as approved and now | 390 × 844 | light |
| [inbox-again-small](img/screens/inbox-again-small.jpg) | The same on a small phone | 375 × 667 | light |
| [inbox-again-small-end](img/screens/inbox-again-small-end.jpg) | The end of that card: the unchanged lines are folded above the two answers | 375 × 667 | light |
| [inbox-stopped](img/screens/inbox-stopped.jpg) | Stop is on | 390 × 844 | dark |
| [inbox-offline](img/screens/inbox-offline.jpg) | The console does not answer: the last questions stay, greyed, with their time | 390 × 844 | dark |
| [console-scoreboard](img/screens/console-scoreboard.jpg) | Console: the four recorded runs | 1440 × 900 | light |
| [console-trace](img/screens/console-trace.jpg) | Console: two runs' lines after the restart | 1440 × 900 | dark |
| [console-offline](img/screens/console-offline.jpg) | Console: Relate is off, and what to start | 1440 × 900 | dark |
| [console-phone](img/screens/console-phone.jpg) | Console on a narrow window | 390 × 844 | light |
| [console-empty](img/screens/console-empty.jpg) | Console: an empty runs folder | 1280 × 800 | light |
| [console-live](img/screens/console-live.jpg) | Console: a live run being followed | 1280 × 800 | light |
| [recorded-local](img/screens/recorded-local.jpg) | Recorded page on this computer: it offers "Start live mode" | 1280 × 800 | light |
| [recorded-public](img/screens/recorded-public.jpg) | The same page under the public address: no live mode | 1280 × 800 | light |

Film: [one whole order](img/screens/whole-order.mp4), from the list to the last delivery, with the power cut and every question.
<!-- to here -->

### A live run

One run through the real console, the real workflow engine, Relate and the simulated supplier, from Start to the last delivery.

<!-- npm run live-run writes from here -->
Taken on 2026-12-24 with Chromium 161.0.8219.4, headless. Page files `7abeeb796b66`, commit `d56f2bebf366 plus changes`. Pictures and film show normal motion, not reduced motion.

**A stand-in answered in the model's place**, so the pictures show the pages, the workflow and the recovery, not the work of a real model. The supplier is simulated. The workflow engine ran on the same computer, and the phone inbox was opened there in a window the size of a phone. The simulated manager was told to wait 25 seconds, so the inbox signed first.

| Picture | State | Size |
|---|---|---|
| [live-1-sign](img/screens/live-1-sign.jpg) | Phone inbox: the whole order waits for a signature, with all its lines open | 390 × 880 |
| [live-2-down](img/screens/live-2-down.jpg) | Live run page: the plug was pulled right after an order went out | 1280 × 880 |
| [live-3-lookup](img/screens/live-3-lookup.jpg) | Back again: it asked the supplier and found the order it had sent | 1280 × 880 |
| [live-4-question](img/screens/live-4-question.jpg) | Phone inbox: one line changed while the computer was down | 390 × 880 |
| [live-5-after-reload](img/screens/live-5-after-reload.jpg) | Phone inbox opened again after the answer: that question is gone, the second signature it needs is next | 390 × 880 |
| [live-6-done](img/screens/live-6-done.jpg) | The run is complete: every part is in, nothing was bought twice | 1280 × 880 |

Film: [the live run and the phone inbox side by side](img/screens/live-run.mp4), 2 times as fast, without sound.

Read afterwards: the page, the run's result and every record of its trace name the same workflow instance, `live-184821-037166cc78-184823`. The supplier's order book has 162 orders of this run for 161 lines, none of them twice. 7 questions were answered in the inbox, the worker was killed once, and the run took 259 seconds with waits shortened.
<!-- npm run live-run ends here -->

To take these again, start the services and run `npm run live-run`. `npm run screens` leaves them as they are.

### Taking the pictures again

To take the first set again after a change to a page:

```bash
npm ci
npx playwright-core install chromium-headless-shell
npm run screens      # needs ffmpeg
```

The set before the change is then in `tests/browser/out/before/`, which git ignores. Look at both sets before you commit. `tests/browser/out/pages.json` has the SHA-256 of every page file in the pictures.

## Loading time

<!-- npm run page-load writes from here -->
Measured on 2026-12-24 from a local server, so without DNS, TLS or compression: 4 Mbit/s, 150 ms, empty cache, commit `d56f2bebf366 plus changes`.

| Page | First paint | Loaded | Requests | Sent |
|---|--:|--:|--:|--:|
| `demo/index.html` | 884 ms | 2177 ms | 21 | 347 KB |
| `demo/live.html` | 704 ms | 1115 ms | 24 | 714 KB |
<!-- up to here -->

`npm run page-load` measures again. `npm run page-load -- https://tony-workbench.github.io/look-again/` measures the public site. Either way `tests/browser/out/page-load.json` has the DNS, TLS and first-byte time, size and cache header of every file.

## Before and after

`npm run compare -- <commit>` puts the pages of an older commit beside those of this folder. In each picture the old page is on the left.

<!-- npm run compare writes from here -->
Taken on 2026-12-24 with Chromium 161.0.8219.4, headless, with reduced motion: commit `d56f2bebf366` against page files `7abeeb796b66`, commit `d56f2bebf366 plus changes`. The line is 4 Mbit/s with 150 ms and an empty cache; the requests are those up to 1.5 seconds after the page loaded. A pixel differs when a colour is more than 8 of 255 away. Before → after.

| Page | Pixels that differ | Requests | Sent, KB | First paint, ms |
|---|---|---|---|---|
| `demo/index.html` | [92.3 %](img/screens/compare-public.jpg) | 14 → 21 | 101 → 347 | 480 → 604 |
| `demo/index.html`, phone | [66.7 %](img/screens/compare-public-phone.jpg) | 14 → 21 | 101 → 347 | 484 → 496 |
| Console, scoreboard | [37.9 %](img/screens/compare-console.jpg) | 13 → 14 | 72 → 92 | 380 → 400 |
| Phone inbox, one question | [65.8 %](img/screens/compare-inbox.jpg) | 10 → 11 | 38 → 58 | 368 → 368 |
| `demo/live.html` | [78.8 %](img/screens/compare-live.jpg) | 21 → 24 | 660 → 714 | 708 → 684 |
| `demo/walkthrough.html` | [99.9 %](img/screens/compare-walkthrough.jpg) | 11 → 23 | 154 → 408 | 464 → 712 |
| `demo/watch.html` | [99.0 %](img/screens/compare-watch.jpg) | 4 → 11 | 77 → 170 | 496 → 640 |
<!-- the comparison ends here -->

What is meant to differ:

- **Every page:** one set of colours (yellow: your turn, green: safely ordered, black: the power cut, red: paid twice or an error), the typeface Figtree, and the eye in one colour. Why: [ui.md](design/ui.md).
- **Public page:** the first screen plays the power cut and the question to the supplier once, then waits for a press. Your own list is below it. After a power cut the order goes on when "Go on ordering" is pressed, or after 30 seconds. Between the last order and the deliveries stand three test letters. The bike pictures and the typeface make it larger.
- **Console, phone inbox and `demo/live.html`:** only the colours, the typeface and the link named Film.
- **`demo/walkthrough.html`:** ten pictures in place of 19, light or dark with the system. An old address with a picture's name opens the picture that has its content now.
- **`demo/watch.html`:** a new film, its controls and chapters below the picture, and for each chapter what to press to do the same.

Any other difference is a fault.

## Tests

| Command | What it does |
|---|---|
| `npm test` | The scripts that need no browser: reading a parts list, the plan, the question cards |
| `npm run test:browser` | Every page used as a person uses it, in headless Chromium |
| `npm run test:engines` | The same in Chromium, WebKit (the engine of Safari) and Firefox |
| `npm run report` | The same as `test:engines`, and writes the table below |
| `npm run check-live` | Opens the public site and compares its version with this folder |

The tests open each page at 320, 360, 375, 390, 426, 440, 768, 900, 1280 and 1440 pixels wide, in both themes, and fail when something is wider than the window, a button is lower than 44 pixels or the page logs an error. They run on simulated suppliers. The console is the real one on copies of the recorded runs; a live run and the inbox use a stand-in for its API.

### Last result

<!-- npm run report writes from here -->
**PASS**: 150 passed, 0 failed, on 2026-12-24.
Page files `7abeeb796b66`, commit `d56f2bebf366 plus changes`, Chromium 161.0.8219.4, WebKit 27.2, Firefox 162.0.1, headless, Darwin 27.2.0 (arm64), node 22.23.4.

| Page | What was tried | Chromium | WebKit | Firefox |
|---|---|---|---|---|
| Console | Every tab opens its own panel, by mouse and by arrow key, with no error on the page | pass | pass | pass |
| Console | The scoreboard shows a broken red line in red and a kept one in green, in both themes | pass | pass | pass |
| Console | A run's detail: its own line count, the killed line, how many spans are shown, and another run picked | pass | pass | pass |
| Console | A slow earlier pick never replaces a later one | pass | pass | pass |
| Console | With Relate off, Approvals and Audit say what to start | pass | pass | pass |
| Console | An empty runs folder: the scoreboard says how to make runs, the other tabs do not break | pass | pass | pass |
| Console | The inbox page of the real console opens with no run | pass | pass | pass |
| Console | A live run: one press starts one run, the page follows it to its end | pass | pass | pass |
| Console | The addresses of the API answer on the recorded runs, and say what is off or wrong | pass | pass | pass |
| Console | An answer in another shape gives one sentence and draws nothing | pass | pass | pass |
| Console | An open question can be answered from the Approvals tab | pass | pass | pass |
| Console | No width overflows on any tab and every button is big enough, in both themes | pass | pass | pass |
| Demo | The first screen shows its whole point without a press or a scroll, on every size and in both themes | pass | pass | pass |
| Demo | Without motion the first screen is complete at once | pass | pass | pass |
| Demo | The sample goes from start to end by pressing only the marked button, which is always in the window | pass | pass | pass |
| Demo | A page that comes back in the middle of an order is not shown before its bike can be painted | pass | pass | pass |
| Demo | After a power cut the visitor decides when it goes on, and starting over there leaves nothing running | pass | pass | pass |
| Demo | While it orders, a slow press on a square opens it, and the keyboard goes from one marked button to the next, but never to the plug or an answer | pass | pass | pass |
| Demo | An order that is open in one tab is not worked on in a second one, until the first is closed | pass | pass | pass |
| Demo | The message about another tab goes away when that tab is closed | pass | pass | pass |
| Demo | A power cut on the line whose price went up: first what was asked, then the question | pass | pass | pass |
| Demo | The recorded run: ten pictures, each fits, and the addresses of the old scenes still open one | pass | pass | pass |
| Phone inbox | One answer: Sending, Sent, the card goes, and it stays gone after a reload | pass | pass | pass |
| Phone inbox | A signature opens every line it is for, and the list stays open when the page reads again | pass | pass | pass |
| Phone inbox | The whole order again: each changed line with both prices comes before the rest and the buttons | pass | pass | pass |
| Phone inbox | One refused line: only that line waits, with its buttons, and nothing else is asked | pass | pass | pass |
| Phone inbox | A double tap on Sign is one answer | pass | pass | pass |
| Phone inbox | Two tabs: the second answer is refused with a plain sentence and the card goes | pass | pass | pass |
| Phone inbox | A refused answer gives the buttons back with the reason, and a changed question is drawn again | pass | pass | pass |
| Phone inbox | The console goes away: the last questions stay, greyed with their time, and come back | pass | pass | pass |
| Phone inbox | A slow older read never replaces a newer one | pass | pass | pass |
| Phone inbox | Stop holds every order and Resume lets them go | pass | pass | pass |
| Phone inbox | Without the key: one sentence, no data, and no more reads | pass | pass | pass |
| Phone inbox | A question for the other role has no buttons | pass | pass | pass |
| Phone inbox | Reads every 2 seconds, not faster | pass | pass | pass |
| Phone inbox | No width overflows and every button is big enough, in both themes | pass | pass | pass |
| Public page | A whole order: nothing before both signatures, a power cut, one lookup, questions, clear to build | pass | pass | pass |
| Public page | An order for one unit never sends 0 pieces: with nothing left, a split is not offered | pass | pass | pass |
| Public page | With the lookup taken out, the same order is sent twice and the page says so | pass | pass | pass |
| Public page | Closing the tab mid-order and opening it again sends nothing twice | pass | pass | pass |
| Public page | A wrong list, a wrong file and a list that is too long each say what to change | pass | pass | pass |
| Public page | A browser that cannot save says so and keeps the plug in | pass | pass | pass |
| Public page | Three rounds of opening and closing a line's offers leave nothing behind, also by keyboard | pass | pass | pass |
| Public page | With a finger any line opens from a list of full size, and the list follows the open line | pass | pass | pass |
| Public page | A slow network and an in-app browser load the sample | pass | pass | pass |
| Public page | No width overflows and every button is big enough, in both themes | pass | pass | pass |
| Public page | Letters a tenth wider than here, as another phone may have, still fit the narrowest window | pass | pass | pass |
| Public page | With reduced motion nothing on the page moves | pass | pass | pass |
| Recorded pages | A shared link of each page shows a picture that is there and large enough | pass | pass | pass |
| Recorded pages | The film plays, a chapter jumps to its time, and nothing lies over the captions | pass | pass | pass |
<!-- the report ends here -->

One test takes the lookup out of the public page and expects a double order: that is the proof that the whole-order test would notice one.

To go through before a publication, headless:

1. Every layout: the widths above, both themes, the normal, empty, loading and error state.
2. Every way through: home, each part, back, every link.
3. The share picture: it is there, it shows this version, and it is at least 600 × 315.
4. The film: it plays past its first second. What was read, heard and measured in it: [notes on the film](../video/notes.md).

Not covered:

- a real iPhone or Android phone, and a screen reader;
- the pages during a live run with a real model and Catalyst ([A live run](#a-live-run) has a stand-in in the model's place and a local engine; the recorded runs cover the agent itself: [results](results.md));
- the page `demo/live.html`, step by step: the page tests check the picture a shared link shows;
- a check of the pages by a person who did not write them.
