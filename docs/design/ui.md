# How the pages are built

Version 2. It covers the public page (`demo/index.html`), the console (`web/static/index.html`) and the phone inbox (`web/static/inbox.html`). There is no design file: the page itself is the design, this document says what its parts are for, and [the pictures](../screens.md) show every state. The recorded pages (`demo/live.html`, `demo/walkthrough.html`, `demo/watch.html`) use the same type and colours. The film shows the public page, so it is recorded again when that page changes in a way a viewer would notice.

## The look

A warehouse and its workshop: a cool, almost white floor, near-black ink, and the yellow of a safety sign with black letters on it. Each strong colour says one thing. Yellow is your turn: the next press, or a question for a person. Green is safely ordered or done. Black is the power cut. Red is money paid twice, or an error. Everything else is ink and grey, also what is selected.

The type is Figtree, in few sizes and heavy for the one message of a screen. The font file is in `demo/shared/fonts/` with its licence, so the pages load nothing from elsewhere. The order is drawn twice: as the bike that fills in part by part, and as a grid of squares, one for each line.

## Tokens

All colours, corners and timings are in [`demo/shared/tokens.css`](../../demo/shared/tokens.css), with a light and a dark value. The three pages load that file.

| Token | Use it for |
|---|---|
| `--bg`, `--panel`, `--panel2` | The page, a card on it, a quiet area inside a card |
| `--line`, `--txt`, `--mut` | Borders, text, secondary text |
| `--acc`, `--onacc` | Your turn: the next press, a question for a person; the text on it |
| `--warntxt` | The same as text on a plain ground |
| `--ok`, `--on`, `--bad` | Safely ordered or done, and the text on it; money paid twice, an error |
| `--off`, `--onoff`, `--offline` | The power cut, the text on it, and its border where the ground is dark |
| `--box`, `--box2` | The supplier's cardboard box |
| `--cellbg`, `--kept`, `--lookup`, `--stale` | Squares: waiting, kept from before the crash, looked up, ordered on old data |
| `--who-manager`, `--who-director`, `--who-deputy` | The person on a signature |
| `--paper`, `--lift`, `--shadow` | A white area in both themes, a small shadow, a large one |
| `--font`, `--mono` | All text; ids and logs |
| `--r-small`, `--r-item`, `--r-control`, `--r-box`, `--r-card`, `--r-pill` | Corners: 6 px for small marks, 8 px for a row in a list, 10 px for buttons and fields, 12 px for a box inside a card, 14 px for cards, round for labels |
| `--tap` | 44 px, the least height of a button or a field |
| `--t-hover`, `--t-move`, `--t-fade` | 0.14 s for hover, 0.22 s for a bar that grows, 0.28 s for something that appears |

Use a token when one fits. A colour that is used once and fits no token stays where it is, with a comment that starts with `one-off`. The second time it is needed, it becomes a token. `npm test` fails on a colour that has neither.

## Parts

| Part | File | States |
|---|---|---|
| Question card | `demo/shared/card.js`, `card.css` | Open, for another person (no buttons), greyed when the console does not answer |
| Answer button | `.qbtn` in `card.css` | Ready, hover, pressed, Sending…, Sent, disabled. The answer that does nothing yet is the quiet one |
| Other buttons | `button` in each page's sheet | The same; `press()` in `demo/shared/ui.js` does Sending… and Sent on all pages |
| Square | `.cell` in `demo/try.css` | Waiting, offers read, order out, ordered, question, delivered, late, selected |
| Open a line | `.openline` in `demo/try.css` | Shown only where a finger can press; follows the open line |
| All lines | `.alllines` in `web/static/inbox.css` | Closed, open; under a signature on the whole order. When the order is approved again the changed lines stand above it, always open, in the same table |
| Run ribbon | `.ribbon` in `web/static/style.css` | One square per line of a recorded run, with a legend that counts them |
| Tabs | `#tabs` in the console | Selected, not selected; arrow keys, Home and End move between them |
| Field | `input`, `textarea`, `select` | Ready, hover, focus, error. The error stands above the field, in red, and names the file or the row |

## Rules for each page

- **Public page.** The first screen plays the whole point in six seconds, once, and then waits: an order goes out, the power is cut, Look Again asks, the supplier has it, the second order is not sent. After that one step at a time, one main button; after a power cut nothing goes on until the visitor has read it and presses, or half a minute has passed. The grid is on the left and the step on the right; on a phone the step comes first. A square is small, so an open line has Previous line and Next line buttons of full size, and with a finger any line opens from a list.
- **Console.** Made for a wide window. On a phone the tabs wrap, so none is hidden.
- **The recorded run and the film.** Ten pictures, one message each. The film's bar is under the picture, so nothing lies over the captions.
- **Phone inbox.** One column. Stop stays at the top. A card shows the supplier, quantity, price, the time to answer by and one button for each answer, and nothing that the manager does not need.

On all three:

- Say what is simulated with the same sentence: "Suppliers, prices and stock are simulated."
- An error says what happened and what to do next. Text that a script changes is in an element with `role="status"` or `role="alert"`.
- When a page cannot reach its server, keep the last content, grey it, and show the time it was read.
- An older answer never replaces a newer one (`newest()` in `ui.js`).
- Hover changes a colour. It does not move or resize anything. With reduced motion nothing moves.

## Changing a page

1. Change the page, and this document in the same commit when a token, a part or a rule changes. Write the change in the list below.
2. After a change in `demo/`, run `npm run stamp`. It writes a hash of each file into the links, so a returning visitor gets the new files.
3. Run `npm run lint`, `npm run typecheck`, `npm test` and `npm run test:browser`.
4. Run `npm run screens` and look at the pictures next to the ones from before.

## Changes

### Version 2

- Own colours and Figtree in place of grey, blue and the system's font, on every page. `--warn`, `--sig` and the three colours for services are gone; a service is a letter in a circle.
- The public page opens with the point of the product as a picture and no longer with a form. Your own list is below it.
- The sample is drawn as the bike it is for. Its order, prices and changes are those of the recorded run.
- Three test letters show what a supplier's answer leads to: a plain yes goes through, an open question or two prices become one card.
- After a power cut the page waits for "Go on ordering".
- One order is worked on in one tab. A second tab says so beside the button that was pressed, and goes on when the first is closed.
- After a press with the keyboard, the focus goes to the next yellow button, else to the message. It never goes by itself to the plug or to an answer, and a held key counts once.
- On a phone the buttons under a picture of the recorded run, and those after a power cut, stay at the lower edge of the window.
- The recorded run is ten pictures instead of nineteen; the old addresses open the picture that has their content.
- The film is one visit to the public page, with chapters and with controls under the picture.
- A keyboard shortcut of the browser no longer moves the recorded page, and its text keeps its size on a phone that is turned.

### Version 1

**Added**

- One token file and one question card for all three pages.
- Tabs that work with the arrow keys, the time to answer by, Sending… and Sent, and greyed questions while the console is away.
- On a signature for the whole order, a list of all its lines to open before signing, and each line that a minimum order makes larger: what is ordered, what is needed and the extra money.
- When the whole order is approved again: the money more or less, then the lines that changed, each with its supplier, pieces and price as approved and now, and the other lines folded. The console names the same changes.
- "Open a line", a list of full size for a finger.
- Tokens for the 8 px and 12 px corners.
- Limits for a parts list (1,000 rows, 1 MB), with errors that name the file or the row.

**Changed**

- Buttons in the console are 44 px high, like those of the other two pages.
- The console follows the light or dark setting of the system.
- The scoreboard shows a broken red line in red and a kept one in green.
- On the public page the card stands 18 px higher, the sample says "every part of an e-bike", and the note about simulated prices is a full sentence.
- In the console the links to the recorded and the live run moved to the right, and the note about what is simulated left the header.
- Squares change colour on hover and no longer grow.

**Fixed**

- The page named a font that it did not ship. It now names the system font it was already showing.
- A slow answer could replace a newer one in the console and the inbox.
