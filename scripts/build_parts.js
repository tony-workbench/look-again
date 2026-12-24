// Turn the Seedream layers (scripts/layer_parts.py writes build/parts/) into the pieces the demo's
// assembly animation moves.
//   npm ci
//   CHROME=/path/to/chrome node scripts/build_parts.js      # writes demo/img/parts/
// Each layer is scaled into its box, so the pieces line up with the photo (1800 x 1004). Every piece
// is saved as a full-size transparent webp (placed at 0,0 it sits where it belongs), plus a tight
// close-up for the cards and a pale whole bike for the outline. parts.json lists each piece's box
// and the offset it flies in from.
const { chromium } = require('playwright-core');
const fs = require('fs'),
  path = require('path');

// Which layer makes which piece, matched on the name the model gave the layer.
// from: 'bike' is the first split, 'front_wheel' the second (the front wheel split from its brake).
const PIECES = [
  { id: 'light_r', kind: 'accessories', name: 'Rear light', off: [-90, -10], from: 'bike', match: /rear light/i },
  { id: 'light_f', kind: 'accessories', name: 'Headlight', off: [90, -60], from: 'bike', match: /headlight/i },
  { id: 'battery', kind: 'electrical', name: 'Battery pack', off: [-150, 150], from: 'bike', match: /battery/i },
  {
    id: 'brake_f',
    kind: 'brakes',
    name: 'Front brake',
    off: [110, 110],
    from: 'front_wheel',
    match: /brake/i,
    not: /excluding brake/i,
  },
  { id: 'cockpit', kind: 'cockpit', name: 'Handlebar and stem', off: [130, -90], from: 'bike', match: /handlebar/i },
  { id: 'saddle', kind: 'cockpit', name: 'Saddle', off: [-30, -110], from: 'bike', match: /saddle/i },
  { id: 'rack', kind: 'accessories', name: 'Rear rack', off: [-90, -110], from: 'bike', match: /rack/i },
  {
    id: 'drive',
    kind: 'drivetrain',
    name: 'Crank, chain and gears',
    off: [0, 150],
    from: 'bike',
    match: /crank|chain|derailleur/i,
    all: true,
  },
  { id: 'frame', kind: 'frame', name: 'Frame and fork', off: [0, -60], from: 'bike', match: /frame/i },
  { id: 'fender_r', kind: 'accessories', name: 'Rear fender', off: [-130, -30], from: 'bike', match: /rear fender/i },
  { id: 'fender_f', kind: 'accessories', name: 'Front fender', off: [130, -40], from: 'bike', match: /front fender/i },
  { id: 'wheel_r', kind: 'wheels', name: 'Rear wheel', off: [-170, 40], from: 'bike', match: /^rear wheel/i },
  {
    id: 'wheel_f',
    kind: 'wheels',
    name: 'Front wheel',
    off: [170, 40],
    from: 'front_wheel',
    match: /excluding brake/i,
  },
];
// Drawn back to front, so a wheel sits behind its fender and the chain over the frame.
const ORDER = [
  'wheel_r',
  'wheel_f',
  'brake_f',
  'frame',
  'battery',
  'rack',
  'fender_r',
  'fender_f',
  'drive',
  'saddle',
  'cockpit',
  'light_f',
  'light_r',
];

const root = path.join(__dirname, '..'),
  work = path.join(root, 'build/parts'),
  outDir = path.join(root, 'demo/img/parts');
const read = (d) => JSON.parse(fs.readFileSync(path.join(work, d, 'layers.json'), 'utf8'));
const png = (d, f) => 'data:image/png;base64,' + fs.readFileSync(path.join(work, d, f)).toString('base64');
const bike = read('bike'),
  front = read('front_wheel');
const frontParent = bike.find((l) => /^front wheel/i.test(l.name || ''));
if (!frontParent) throw new Error('no front wheel layer in build/parts/bike');

// Each piece: the layers it is made of, with the box each one is drawn into, in base-image pixels.
const plan = PIECES.map((pc) => {
  const pool = pc.from === 'bike' ? bike : front;
  const hits = pool.filter((l) => l.box && pc.match.test(l.name || '') && !(pc.not && pc.not.test(l.name || '')));
  if (!hits.length) throw new Error(`no layer for ${pc.id}`);
  return {
    ...pc,
    layers: (pc.all ? hits : hits.slice(0, 1)).map((l) => ({
      src: png(pc.from, l.file),
      box: l.box,
      sub: pc.from === 'front_wheel',
    })),
  };
});

(async () => {
  const b = await chromium.launch({ headless: true, executablePath: process.env.CHROME });
  const p = await (await b.newContext()).newPage();
  const res = await p.evaluate(
    async ({ plan, ORDER, base, parent }) => {
      const load = (s) =>
        new Promise((ok, no) => {
          const im = new Image();
          im.onload = () => ok(im);
          im.onerror = no;
          im.src = s;
        });
      const baseIm = await load(base),
        BW = baseIm.width,
        BH = baseIm.height,
        W = 1800,
        H = Math.round((W * BH) / BW),
        k = W / BW;
      const parentIm = await load(parent.src),
        [px0, py0, px1, py1] = parent.box;
      const sx = (px1 - px0) / parentIm.width,
        sy = (py1 - py0) / parentIm.height;
      // a box inside the front-wheel layer, moved into the base picture
      const lift = ([x0, y0, x1, y1]) => [px0 + x0 * sx, py0 + y0 * sy, px0 + x1 * sx, py0 + y1 * sy];
      const cv = (w = W, h = H) => {
        const c = document.createElement('canvas');
        c.width = w;
        c.height = h;
        return c;
      };
      const out = {},
        meta = {},
        canv = {};
      for (const pc of plan) {
        const c = cv(),
          g = c.getContext('2d');
        g.imageSmoothingQuality = 'high';
        for (const l of pc.layers) {
          const im = await load(l.src),
            [x0, y0, x1, y1] = l.sub ? lift(l.box) : l.box;
          g.drawImage(im, x0 * k, y0 * k, (x1 - x0) * k, (y1 - y0) * k);
        }
        const d = g.getImageData(0, 0, W, H).data;
        let bx0 = W,
          by0 = H,
          bx1 = 0,
          by1 = 0;
        for (let i = 3; i < d.length; i += 4)
          if (d[i] > 127) {
            const q = (i - 3) / 4,
              x = q % W,
              y = (q / W) | 0;
            if (x < bx0) bx0 = x;
            if (x > bx1) bx1 = x;
            if (y < by0) by0 = y;
            if (y > by1) by1 = y;
          }
        canv[pc.id] = c;
        meta[pc.id] = { id: pc.id, kind: pc.kind, name: pc.name, off: pc.off, box: [bx0, by0, bx1, by1] };
        out['piece-' + pc.id] = c.toDataURL('image/webp', 0.75);
        const x0 = Math.max(0, bx0 - 8),
          y0 = Math.max(0, by0 - 8),
          x1 = Math.min(W, bx1 + 8),
          y1 = Math.min(H, by1 + 8);
        const s = Math.min(1, 360 / Math.max(x1 - x0, y1 - y0)),
          t = cv(Math.round((x1 - x0) * s), Math.round((y1 - y0) * s));
        const tg = t.getContext('2d');
        tg.imageSmoothingQuality = 'high';
        tg.drawImage(c, x0, y0, x1 - x0, y1 - y0, 0, 0, t.width, t.height);
        out['close-' + pc.id] = t.toDataURL('image/webp', 0.9);
      }
      const whole = cv(),
        wg = whole.getContext('2d');
      for (const id of ORDER) wg.drawImage(canv[id], 0, 0);
      out.bike = whole.toDataURL('image/webp', 0.75);
      return { out, pieces: plan.map((pc) => meta[pc.id]), W, H };
    },
    {
      plan: plan.map(({ match, not, ...r }) => r),
      ORDER,
      base: png('bike', bike[0].file),
      parent: { src: png('bike', frontParent.file), box: frontParent.box },
    },
  );
  fs.mkdirSync(outDir, { recursive: true });
  for (const [n, d] of Object.entries(res.out))
    fs.writeFileSync(path.join(outDir, n + '.webp'), Buffer.from(d.split(',')[1], 'base64'));
  fs.writeFileSync(
    path.join(outDir, 'parts.json'),
    JSON.stringify({ w: res.W, h: res.H, order: ORDER, pieces: res.pieces }, null, 1),
  );
  await b.close();
})();
