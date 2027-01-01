import { hasScaleMismatch } from "./validation";
test.each([
  ["Net -$18k, -$6k, $0, $7k, $24k", [-18, -6, 0, 7, 24], true],
  ["Total $72k $96k $131k $88k", [72000, 96000, 131000, 88000], false],
  [
    "Revenue $340k, $390k, $370k. Costs $220k, $270k, $205k.",
    [120, 120, 165],
    true,
  ],
  ["$1.02M, $890k, $0", [1.02, 0.89, 0], true],
  ["$1.02M, $890k, $0", [1020000, 890000, 0], false],
  ["$4,000 and $8,000", [4, 8], true],
  ["Jan $4k and Feb $8k. Forecast from $4 to $8.", [4, 8], false],
  ["$4k and $8k", [4, 9], false],
  ["$1M and $2M", [1, NaN], false],
  ["No supplied values", [1, 2], false],
  ["$4k only", [4, 4], false],
  ["-$-4k and $8k", [-4, 8], false],
  ["$4k and $8k", [4], false],
] as const)(
  "checks magnitudes only with consistent evidence: %s",
  (q, v, want) => {
    expect(hasScaleMismatch(q, v)).toBe(want);
  }
);
