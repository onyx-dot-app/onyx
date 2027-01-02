import type { ReactNode } from "react";
import type { useTranslations } from "next-intl";
import { ProgressBar, Text } from "@opal/components";
import { array, scalar } from "@onyx-ai/dil/expressions";
import { numberProp, stringProp, type View } from "@onyx-ai/dil/dilRuntime";
import type { AnswerFormat } from "./format";
import AnswerChart from "./AnswerChart";
import { Donut } from "./Donut";
import { Funnel } from "./Funnel";
import { Gantt } from "./Gantt";
import { Heatmap } from "./Heatmap";

interface PartOptions {
  title: string;
  format: AnswerFormat;
  t: ReturnType<typeof useTranslations<"chat.messages.calculator">>;
  unavailable: string;
}

/** A part that shows data. It throws on a wrong property, so the card calls
 * it in its own render and shows its notice. */
export function renderPart(
  v: View,
  { title, format, t, unavailable }: PartOptions
): ReactNode {
  const { props: p, tag, chart } = v;
  const label = stringProp(p, "label", "");
  const unit = stringProp(p, "unit", "number");
  const percent = (n: number) => format(Math.round(n * 10) / 10, "percent");
  switch (tag) {
    case "metric": {
      const metric = p.get("value");
      return (
        <div
          className="dil-metric"
          aria-live="polite"
          data-tone={stringProp(p, "tone", "")}
        >
          <Text as="p" font="main-ui-body" color="text-03">
            {label}
          </Text>
          <div className="font-heading-section">
            {typeof metric === "string" && metric.trim() && unit === "number"
              ? metric
              : format(numberProp(p, "value"), unit, true)}
          </div>
        </div>
      );
    }
    case "progress": {
      const value = numberProp(p, "value"),
        max = numberProp(p, "max", 100);
      if (max <= 0) throw Error();
      return (
        <div className="dil-box">
          <Text as="p" font="main-ui-action">
            {`${label} ${format(value, unit)}`}
          </Text>
          <ProgressBar
            aria-label={label || title}
            color="blue"
            value={Math.min(max, Math.max(0, value))}
            max={max}
          />
        </div>
      );
    }
    case "table":
      return (
        <div className="dil-table">
          <table aria-label={title}>
            <thead>
              <tr>
                {array(p.get("columns")).map((x, i) => (
                  <th scope="col" key={i}>
                    {String(scalar(x))}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {array(p.get("rows")).map((r, i) => (
                <tr key={i}>
                  {array(r).map((x, j) => (
                    <td key={j}>
                      {typeof x === "number"
                        ? format(x, unit)
                        : String(scalar(x))}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      );
    case "unavailable":
      return (
        <Text as="p" font="main-ui-body" color="text-03">
          {unavailable}
        </Text>
      );
    case "chart": {
      if (!chart) throw Error();
      return (
        <AnswerChart
          key={JSON.stringify([chart.axis, chart.rows.map((r) => r.label)])}
          title={title}
          chart={chart}
          format={format}
        />
      );
    }
    case "heatmap":
      if (!v.heatmap) throw Error();
      return (
        <Heatmap
          title={label || title}
          heatmap={v.heatmap}
          format={(n) => format(n, unit)}
        />
      );
    case "gantt":
      if (!v.gantt) throw Error();
      return (
        <Gantt title={title} gantt={v.gantt} format={(n) => format(n, unit)} />
      );
    case "donut":
    case "pie":
      if (!v.donut) throw Error();
      return (
        <Donut
          title={label || title}
          donut={v.donut}
          format={(n) => format(n, unit)}
          percent={percent}
        />
      );
    case "funnel":
      if (!v.funnel) throw Error();
      return (
        <Funnel
          title={label || title}
          funnel={v.funnel}
          format={(n) => format(n, unit)}
          step={(n) => t("ofPrevious", { percent: percent(n) })}
        />
      );
    default:
      throw Error("Unsupported layout");
  }
}
