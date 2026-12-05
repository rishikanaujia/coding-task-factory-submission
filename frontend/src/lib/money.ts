/**
 * Money and token counts, as text.
 *
 * Amounts come from the API as decimal text ("12.340000") so that nothing is
 * lost on the way; they are turned into numbers here only to be shown.
 */

/** "$12.34", "$0.0081": two decimals, or up to four for a small amount. */
export function formatMoney(
  amount: string | number | null | undefined,
  currency: string,
): string {
  if (amount === null || amount === undefined) return "Not priced";
  const value = Number(amount);
  if (!Number.isFinite(value)) return "Not priced";
  // A fraction of a cent matters for one attempt and is noise in a total.
  const small = value !== 0 && Math.abs(value) < 1;
  try {
    return new Intl.NumberFormat("en-GB", {
      style: "currency",
      currency,
      currencyDisplay: "narrowSymbol",
      minimumFractionDigits: 2,
      maximumFractionDigits: small ? 4 : 2,
    }).format(value);
  } catch {
    // A currency code this browser does not know: the code itself.
    return `${value.toFixed(small ? 4 : 2)} ${currency}`;
  }
}

/** "1,250,000" */
export function formatCount(count: number): string {
  return count.toLocaleString("en-GB");
}

/** "November 2026", from "2026-11". */
export function monthName(month: string): string {
  const [year, number] = month.split("-").map(Number);
  return new Date(Date.UTC(year, number - 1, 1)).toLocaleDateString("en-GB", {
    month: "long",
    year: "numeric",
    timeZone: "UTC",
  });
}

/** The first day of the month after "2026-11", as "1 December". */
export function nextMonthStarts(month: string): string {
  const [year, number] = month.split("-").map(Number);
  return new Date(Date.UTC(year, number, 1)).toLocaleDateString("en-GB", {
    day: "numeric",
    month: "long",
    timeZone: "UTC",
  });
}
