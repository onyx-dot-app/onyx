import { useContext, useState } from "react";
import { useTranslations } from "next-intl";
import { Section } from "@opal/layouts";
import { Button } from "@opal/components";
import { SvgDownload, SvgZoomOut } from "@opal/icons";
import type { ChartData } from "@onyx-ai/dil/dilRuntime";
import { chartCsv, shownValues, type Series } from "@onyx-ai/dil/analysis";
import { Plot } from "./Plot";
import { palette } from "./plotMarks";
import { SaveCsv } from "./state";
interface AnswerChartProps {
  title: string;
  chart: ChartData;
  format: (value: number, unit: string) => string;
}
// The axes show dollars and percent. The key names every other unit.
function named({ label, format }: ChartData["rows"][number]) {
  const words = ` ${label.replace(/[()[\],]/g, " ")} `;
  return ["number", "usd", "percent"].includes(format) ||
    words.includes(` ${format} `)
    ? label
    : `${label} (${format})`;
}
export default function AnswerChart({
  title,
  chart,
  format,
}: AnswerChartProps) {
  const t = useTranslations("chat.messages.calculator");
  const saveCsv = useContext(SaveCsv);
  const [table, setTable] = useState(false);
  const [hidden, setHidden] = useState<number[]>([]);
  const [range, setRange] = useState<[number, number] | null>(null);
  const all = chart.rows;
  const unit = all.find((s) => !s.right)?.format ?? "number";
  const [start, end] = range ?? [0, chart.axis.length - 1];
  const axis = chart.axis.slice(start, end + 1);
  const visible: Series[] = all.flatMap((s, index) =>
    hidden.includes(index)
      ? []
      : [
          {
            index,
            kind: s.kind,
            label: s.label,
            right: s.right,
            unit: s.format,
            values: shownValues(s.kind, s.data).slice(start, end + 1),
            whole: { values: s.data, start },
          },
        ]
  );
  const target = chart.target;
  const fmt = (n: number) => format(n, unit);
  const rightUnit = all.find((s) => s.right)?.format;
  const fmtOf = (s: Series, n: number) => format(n, s.unit ?? unit);
  return (
    <div className="answer-chart" dir="ltr">
      <div className="answer-chart-key">
        {all.map((s, index) => (
          <span key={index} data-muted={hidden.includes(index)}>
            <i
              style={{
                background: palette[index],
                height: s.kind === "trend" ? 3 : 9,
              }}
            />
            {all.length === 1 ? (
              <span className="font-secondary-action">{named(s)}</span>
            ) : (
              <Button
                size="sm"
                prominence="tertiary"
                aria-pressed={!hidden.includes(index)}
                onClick={() => {
                  if (hidden.includes(index))
                    setHidden(hidden.filter((i) => i !== index));
                  else if (visible.length > 1) setHidden([...hidden, index]);
                  else setHidden([]);
                }}
              >
                {named(s)}
              </Button>
            )}
          </span>
        ))}
        {target && (
          <span className="font-secondary-body">
            <i className="chart-target" />
            {target.label} · {fmt(target.value)}
          </span>
        )}
        <div className="ms-auto">
          <Section flexDirection="row" height="auto" gap={0}>
            {range && (
              <Button
                icon={SvgZoomOut}
                size="sm"
                prominence="tertiary"
                aria-label={t("zoomOut")}
                tooltip={t("zoomOut")}
                onClick={() => setRange(null)}
              />
            )}
            <Button
              size="sm"
              prominence="tertiary"
              onClick={() => setTable(!table)}
            >
              {t(table ? "chart" : "table")}
            </Button>
            <Button
              size="sm"
              prominence="tertiary"
              aria-label={t("csv")}
              tooltip={t("csv")}
              icon={SvgDownload}
              onClick={() =>
                saveCsv("chart.csv", chartCsv(axis, visible, unit, target))
              }
            />
          </Section>
        </div>
      </div>
      {table ? (
        <div className="max-h-64 overflow-auto">
          <table className="w-full font-main-ui-body" aria-label={title}>
            <thead>
              <tr>
                <th scope="col" aria-label={title} />
                {visible.map((s) => (
                  <th key={s.index}>{s.label}</th>
                ))}
                {target && <th>{target.label}</th>}
              </tr>
            </thead>
            <tbody>
              {axis.map((label, i) => (
                <tr key={i}>
                  <th scope="row">{label}</th>
                  {visible.map((s) => (
                    <td key={s.index}>{fmtOf(s, s.values[i] ?? NaN)}</td>
                  ))}
                  {target && <td>{fmt(target.value)}</td>}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <Plot
          title={title}
          unit={unit}
          rightUnit={rightUnit}
          adjacent={chart.histogram}
          numeric={chart.numeric}
          extent={chart.extent}
          axis={axis}
          series={visible}
          target={target}
          format={fmt}
          formatSeries={fmtOf}
          onZoom={(a, b) =>
            setRange([start + Math.min(a, b), start + Math.max(a, b)])
          }
        />
      )}
      {range || hidden.length > 0 ? (
        <div className="font-secondary-body text-text-03">
          {t("window", { from: axis[0] ?? "", to: axis.at(-1) ?? "" })}
        </div>
      ) : (
        !table &&
        axis.length > 12 && (
          <div className="font-secondary-body text-text-03">{t("zoom")}</div>
        )
      )}
    </div>
  );
}
