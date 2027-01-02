function toCalendarDay(date: Date): string {
  const month = `${date.getMonth() + 1}`.padStart(2, "0");
  const day = `${date.getDate()}`.padStart(2, "0");
  return `${date.getFullYear()}-${month}-${day}`;
}

// Local calendar days, not UTC ones: toISOString() on a local-midnight Date
// shifts the whole series back a day for users at positive UTC offsets.
// endDate keeps its default for AgentStats, which charts up to "now".
export function getDatesList(startDate: Date, endDate = new Date()): string[] {
  const datesList: string[] = [];

  for (let d = new Date(startDate); d <= endDate; d.setDate(d.getDate() + 1)) {
    datesList.push(toCalendarDay(d));
  }

  return datesList;
}

export interface TopSpend {
  key: string;
  costCents: number;
}

/** The key with the highest total spend, or null when nothing was spent. */
export function topSpend<TRecord extends { cost_cents: number }>(
  records: TRecord[],
  keyOf: (record: TRecord) => string
): TopSpend | null {
  const spend = new Map<string, number>();
  for (const record of records) {
    const key = keyOf(record);
    spend.set(key, (spend.get(key) ?? 0) + record.cost_cents);
  }
  let top: TopSpend | null = null;
  for (const [key, costCents] of spend) {
    if (costCents > (top?.costCents ?? 0)) top = { key, costCents };
  }
  return top;
}
