import { scheduleError } from "@/lib/scheduledTasks/schedule";

describe("scheduleError", () => {
  it("accepts an interval that is longer than a cron step", () => {
    expect(
      scheduleError("interval", { unit: "minutes", every: 90 })
    ).toBeNull();
    expect(scheduleError("interval", { unit: "hours", every: 48 })).toBeNull();
  });

  it("returns a stable error code for each invalid schedule", () => {
    expect(scheduleError("interval", { unit: "hours", every: 0 })).toBe(
      "intervalNotPositiveInteger"
    );
    expect(scheduleError("interval", { unit: "days", every: 1 })).toBe(
      "dayIntervalTimeRequired"
    );
    expect(
      scheduleError("daily_weekly", { time_of_day: "", weekdays: [] })
    ).toBe("timeRequired");
    expect(
      scheduleError("daily_weekly", { time_of_day: "09:00", weekdays: [7] })
    ).toBe("weekdayOutOfRange");
    expect(scheduleError("advanced", { cron: "  " })).toBe("cronRequired");
    expect(scheduleError("advanced", { cron: "0 9 * *" })).toBe(
      "cronFieldCount"
    );
  });

  it("refuses an interval shorter than the minimum", () => {
    expect(scheduleError("interval", { unit: "minutes", every: 30 }, 60)).toBe(
      "intervalBelowMinimum"
    );
    expect(scheduleError("interval", { unit: "hours", every: 1 }, 90)).toBe(
      "intervalBelowMinimum"
    );
    expect(
      scheduleError("interval", { unit: "minutes", every: 60 }, 60)
    ).toBeNull();
    expect(
      scheduleError("daily_weekly", { time_of_day: "09:00", weekdays: [] }, 60)
    ).toBeNull();
  });
});
