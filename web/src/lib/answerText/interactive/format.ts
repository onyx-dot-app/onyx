import { useMemo } from "react";
import { useLocale } from "next-intl";

export function useAnswerFormat() {
  const locale = useLocale();
  return useMemo(() => {
    const number = new Intl.NumberFormat(locale, { maximumFractionDigits: 4 });
    const metricNumber = new Intl.NumberFormat(locale, {
      maximumFractionDigits: 2,
    });
    const usd = new Intl.NumberFormat(locale, {
      style: "currency",
      currency: "USD",
      minimumFractionDigits: 0,
      maximumFractionDigits: 2,
    });
    const percent = new Intl.NumberFormat(locale, {
      style: "percent",
      maximumFractionDigits: 4,
    });
    return (value: number, unit: string, metric = false) =>
      !Number.isFinite(value)
        ? "—"
        : unit === "usd"
          ? usd.format(value)
          : unit === "percent"
            ? percent.format(value / 100)
            : (metric && Math.abs(value) >= 1 ? metricNumber : number).format(
                value
              ) + (unit === "number" ? "" : " " + unit);
  }, [locale]);
}

export type AnswerFormat = ReturnType<typeof useAnswerFormat>;
