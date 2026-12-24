// Reading a parts list: the rows a person pasted or uploaded, or a sentence that says what to change.
import { LIST } from './content.js';

/** @typedef {{ part: string, name: string, per: number, target: number }} Part */

const HEADER = /^(qty|quantity|per|units)(?:[ _/].*)?$/i;
const SEPARATOR = /\t|;|,(?=(?:[^"]*"[^"]*")*[^"]*$)/; // a comma inside quotes is part of the name
/** @param {number} value */
const count = (value) => value.toLocaleString('en-US');

/** The rows of a list: part number, name, quantity per unit, target price (optional). One wrong row refuses
 * the whole list, so nothing is ordered from half a list. Too many rows is said first, then the first wrong row.
 * @param {string} text @returns {Part[]} */
export function parseList(text) {
  const rows = text
    .replace(/^\uFEFF/, '')
    .split(/\r?\n/)
    .map((line, i) => ({ row: i + 1, line: line.trimEnd() })) // a tab at the start is an empty first cell
    .filter(({ line }) => line.replace(/[,;\s]/g, ''))
    .map(({ row, line }) => ({ row, cells: line.split(SEPARATOR).map((c) => c.trim().replace(/^"|"$/g, '')) }));
  if (HEADER.test(rows[0]?.cells[2] || '')) rows.shift();
  if (!rows.length) throw new Error('Enter at least one part number, name and quantity.');
  if (rows.length > LIST.rows)
    throw new Error(
      `This list has ${count(rows.length)} rows; the most is ${count(LIST.rows)}. Split it and order each part.`,
    );
  return rows.map(({ row, cells }) => {
    const [part, name, quantity, price] = cells;
    const per = Number(quantity);
    const target = Number(price || 0);
    if (!part || cells.length > 4 || !(per > 0 && per <= LIST.perUnit))
      throw new Error(`Row ${row}: check the part number and quantity (above 0, up to ${count(LIST.perUnit)}).`);
    if (!Number.isFinite(target) || target < 0)
      throw new Error(`Row ${row}: enter a non-negative target price or leave it blank.`);
    return { part, name: name || part, per, target };
  });
}

/** Why an uploaded file cannot be a list, or '' when it can be read. The reason names the file.
 * @param {{ name: string, size: number }} file */
export function fileProblem({ name, size }) {
  const type = name.slice(name.lastIndexOf('.')).toLowerCase();
  if (!LIST.types.includes(type)) return `${name}: this format cannot be read. Use ${LIST.types.join(', ')}.`;
  if (size > LIST.bytes) return `${name}: the file is ${(size / LIST.bytes).toFixed(1)} MB; the most is 1 MB.`;
  if (!size) return `${name}: the file is empty.`;
  return '';
}
/** @param {File} file @returns {Promise<string>} */
export async function readFile(file) {
  const problem = fileProblem(file);
  if (problem) throw new Error(problem);
  const text = await file.text().catch(() => null);
  if (text === null) throw new Error(`${file.name}: the file could not be read. Paste the list instead.`);
  if (text.includes('\0')) throw new Error(`${file.name}: this is not a text file. Save the sheet as CSV first.`);
  return text;
}
