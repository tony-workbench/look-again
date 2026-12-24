// Which piece of the bike picture (demo/img/parts/piece-*.webp) an order line belongs to: by its line number
// where the kind is not enough, else by its kind. Screws, labels and packaging have no place on the bike.
/** @type {Record<number, string | string[]>} */
const BY_LINE = {
  ...{ 16: 'saddle', 17: 'saddle', 18: 'saddle', 122: 'cockpit', 123: 'cockpit', 124: 'cockpit' },
  ...{ 127: 'light_f', 128: 'light_r', 46: 'fender_f', 48: 'fender_f', 47: 'fender_r', 49: 'fender_r', 57: 'fender_r' },
  ...{ 50: 'rack', 51: 'rack', 59: 'rack', 52: 'light_f', 54: 'light_f', 58: 'light_f', 53: 'light_r', 55: 'light_r' },
  ...{ 56: 'wheel_f', 136: 'wheel_f', 138: 'wheel_f', 143: 'wheel_f', 146: 'wheel_f', 149: 'wheel_f' },
  ...{ 140: ['wheel_f', 'wheel_r'], 141: ['wheel_f', 'wheel_r'], 142: ['wheel_f', 'wheel_r'] },
  148: ['wheel_f', 'wheel_r'],
};
/** @type {Record<string, string>} */
const BY_KIND = {
  frame: 'frame',
  cockpit: 'cockpit',
  brakes: 'brake_f',
  drivetrain: 'drive',
  accessories: 'rack',
  electrical: 'battery',
  wheels: 'wheel_r',
};
/** @param {number} line @param {string} [kind] @returns {string[]} */
export const piecesOf = (line, kind) => [BY_LINE[line] ?? BY_KIND[kind] ?? []].flat();
