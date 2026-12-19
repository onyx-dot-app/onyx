import { createFormatter } from "next-intl";
import { formatUsdCents } from "@/views/admin/SpendingLimitsPage/summary";

const format = createFormatter({ locale: "en", timeZone: "UTC" });

test("a budget shows every decimal the cost input takes", () => {
  expect(formatUsdCents(format, 500)).toBe("$5");
  expect(formatUsdCents(format, 123.9)).toBe("$1.239");
  expect(formatUsdCents(format, 0.000001)).toBe("$0.00000001");
});
