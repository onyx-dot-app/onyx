// Compare against the user's explicit dollar amounts, never the assistant's
// own prose. A dropped suffix loses information: don't silently rescale.
export function hasScaleMismatch(question: string, series: readonly number[]) {
  if (!question.includes("$") || question.length > 32768) return false;
  const values = series.filter((v) => Number.isFinite(v) && v !== 0);
  if (new Set(values).size < 2) return false;
  const amounts: number[] = [];
  for (const m of question.matchAll(
    /(-?)\$\s*(-?)((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)([kKmM]?)\b/g
  )) {
    if (amounts.length >= 240 || !m[3] || (m[1] && m[2])) return false;
    const suffix = m[4]?.toLowerCase();
    const scale = suffix === "k" ? 1000 : suffix === "m" ? 1e6 : 1;
    amounts.push(
      (m[1] || m[2] ? -1 : 1) * Number(m[3].replaceAll(",", "")) * scale
    );
  }
  if (amounts.length < values.length) return false;
  // Compare complete rows, including repeated amounts. A second parallel
  // input row can also describe differences such as revenue less costs.
  const n = series.length;
  const candidates: number[][] = [];
  for (let i = 0; i + n <= amounts.length; i += n)
    candidates.push(amounts.slice(i, i + n));
  if (amounts.length === 2 * n)
    candidates.push(
      amounts.slice(0, n).map((v, i) => v - (amounts[n + i] ?? NaN))
    );
  const matches = (scale: number) =>
    candidates.some((row) =>
      row.every(
        (amount, i) => Math.abs(amount - (series[i] ?? NaN) * scale) < 0.005
      )
    );
  return !matches(1) && (matches(1000) || matches(1e6));
}
