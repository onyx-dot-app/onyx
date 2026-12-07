function toCalendarDay(date: Date): string {
  const month = `${date.getMonth() + 1}`.padStart(2, "0");
  const day = `${date.getDate()}`.padStart(2, "0");
  return `${date.getFullYear()}-${month}-${day}`;
}

export function getDatesList(startDate: Date, endDate = new Date()): string[] {
  const datesList: string[] = [];

  for (let d = new Date(startDate); d <= endDate; d.setDate(d.getDate() + 1)) {
    datesList.push(toCalendarDay(d));
  }

  return datesList;
}
