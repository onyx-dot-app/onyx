import { daysLeftOn, trialPhase } from "@/lib/playground-trial/days";

// Local times, so the tests hold in any time zone.
const at = (day: number, hour = 12) => new Date(2026, 11, day, hour, 0);

describe("days left", () => {
  test("counts calendar days to the end date", () => {
    expect(daysLeftOn(at(21, 9), at(9, 18))).toBe(12);
  });

  test("is 0 on the last day, whatever the hour", () => {
    expect(daysLeftOn(at(21, 23), at(21, 0))).toBe(0);
  });

  test("goes negative after the end", () => {
    expect(daysLeftOn(at(21), at(22))).toBe(-1);
  });
});

describe("trial phase", () => {
  test.each([
    [at(21, 9), at(9), "early"],
    [at(21, 9), at(17), "early"],
    [at(21, 9), at(18), "last"],
    [at(21, 9), at(20, 23), "last"],
    [at(21, 18), at(21, 9), "today"],
    [at(21, 9), at(21, 10), "ended"],
    [at(21, 9), at(25), "ended"],
  ])("ending %s, at %s, is %s", (end, now, phase) => {
    expect(trialPhase(end, now)).toBe(phase);
  });
});
