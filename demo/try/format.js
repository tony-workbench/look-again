// How the browser order writes money and counts.

/** Dollars: cents under $100, and four decimals for a price under a dollar. @param {number} value */
export const usd = (value) =>
  `$${Number(value).toLocaleString('en-US', {
    minimumFractionDigits: value < 100 ? 2 : 0,
    maximumFractionDigits: value < 1 ? 4 : value < 100 ? 2 : 0,
  })}`;
/** @param {number} value */
export const num = (value) => Number(value).toLocaleString('en-US');
