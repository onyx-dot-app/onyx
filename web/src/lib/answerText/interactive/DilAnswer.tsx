"use client";
import {
  createElement,
  useMemo,
  Fragment,
  useState,
  useContext,
  type ReactNode,
} from "react";
import { useTranslations } from "next-intl";
import { richNodes } from "@opal/utils";
import {
  Button,
  InputSlider,
  InputSwitch,
  Tabs,
  Text,
  ProgressBar,
  InputSingleSelect,
} from "@opal/components";
import { SvgBarChart, SvgCode, SvgEye, SvgRefreshCw } from "@opal/icons";
import AnswerChart from "./AnswerChart";
import { useAnswerFormat } from "./format";
import "./calculator.css";
import { AnswerQuestion, BlockOffset, DilState } from "./state";
import { array, scalar, type Scalar } from "@onyx-ai/dil/expressions";
import { createDilParser, findComputation } from "@onyx-ai/dil/dilParser";
import {
  evaluateDil,
  numberProp,
  stringProp,
  type View,
} from "@onyx-ai/dil/dilRuntime";
import { useComputation } from "./useComputation";
import { AnswerDisclosure } from "./AnswerDisclosure";
import { Playback } from "./Playback";
import { Heatmap } from "./Heatmap";
import { Gantt } from "./Gantt";
import { Funnel } from "./Funnel";
import { Donut } from "./Donut";
import { Field } from "./Field";
import { SendButton } from "./SendButton";
import { drawingEvents } from "./drawingEvents";
import type { Changes } from "@onyx-ai/dil/events";
import "./dil.css";

interface DilAnswerProps {
  source: string;
  open: boolean;
  streaming: boolean;
  offset: number;
}
export function DilAnswer({ source, open, streaming, offset }: DilAnswerProps) {
  const t = useTranslations("chat.messages.calculator");
  const widget = useTranslations("chat.messages.widget");
  const notice = useTranslations("chat.messages.widget.notice");
  const question = useContext(AnswerQuestion);
  const memory = useContext(DilState);
  const position = useContext(BlockOffset) + offset;
  const [state, setState] = useState(
    () => memory?.get(position) ?? new Map<string, Scalar>()
  );
  const [parse] = useState(createDilParser);
  const [inspect, setInspect] = useState(false);
  const format = useAnswerFormat();
  const firstComputation = findComputation(source);
  const scripted = firstComputation >= 0;
  const [preview, setPreview] = useState<Changes | null>(null);
  const [epoch, interrupt] = useState(0);
  const current = useMemo(
    () => (preview ? new Map([...state, ...preview]) : state),
    [state, preview]
  );
  const computed = useComputation({
    source: scripted && !open ? source : "",
    state: current,
    question,
  });
  function update(next: Map<string, Scalar>) {
    memory?.set(position, next);
    setState(next);
  }
  function commit(changes: Changes) {
    interrupt((n) => n + 1);
    update(new Map([...state, ...changes]));
  }
  function renderTabs(items: View[], title: string, defaultValue?: Scalar) {
    const id = "tab:" + items[0]?.key;

    const initial = items.findIndex(
      (v) =>
        defaultValue !== undefined &&
        (v.props.get("id") === defaultValue ||
          v.props.get("value") === defaultValue ||
          v.props.get("label") === defaultValue)
    );
    const selected = Number(state.get(id) ?? Math.max(0, initial));
    const index = items[selected] ? selected : 0;
    const active = items[index];
    if (!active) return null;
    return (
      <Tabs
        key={id}
        variant="contained"
        value={String(index)}
        onValueChange={(v) => update(new Map(state).set(id, Number(v)))}
        gap={3}
      >
        <Tabs.List enableScrollArrows aria-label={title}>
          {items.map((v, i) => (
            <Tabs.Trigger key={v.key} value={String(i)}>
              {stringProp(v.props, "label")}
            </Tabs.Trigger>
          ))}
        </Tabs.List>
        <Tabs.Content key={active.key} value={String(index)}>
          <div className="dil-box">{nodes(active.children, title, true)}</div>
        </Tabs.Content>
      </Tabs>
    );
  }
  function nodes(
    items: View[],
    title: string,
    autoLayout = false,
    defaultValue?: Scalar
  ): ReactNode {
    const result: ReactNode[] = [];
    for (let i = 0; i < items.length; i++) {
      const v = items[i];
      if (!v) continue;
      if (v.tag === "tab") {
        let end = i + 1;
        while (items[end]?.tag === "tab") end++;
        result.push(renderTabs(items.slice(i, end), title, defaultValue));
        i = end - 1;
        continue;
      }
      if (autoLayout && v.tag === "metric" && items[i + 1]?.tag === "metric") {
        let end = i + 2;
        while (items[end]?.tag === "metric") end++;
        result.push(
          <div className="dil-metrics" key={v.key}>
            {nodes(items.slice(i, end), title)}
          </div>
        );
        i = end - 1;
        continue;
      }
      if (v.tag === "detail" && v.props.has("value") && !v.children.length) {
        const facts = [v];
        while (i + 1 < items.length) {
          const next = items[i + 1];
          if (
            next?.tag !== "detail" ||
            next.children.length ||
            !next.props.has("value")
          )
            break;
          facts.push(next);
          i++;
        }
        result.push(
          <div key={v.key} className="dil-facts">
            {facts.map((fact) => (
              <div className="dil-fact" key={fact.key}>
                <Text
                  font="main-ui-body"
                  color="text-03"
                  wordWrap="wrap-anywhere"
                >
                  {stringProp(fact.props, "label", "")}
                </Text>
                <Text font="main-content-emphasis">
                  {stringProp(fact.props, "value")}
                </Text>
              </div>
            ))}
          </div>
        );
      } else
        result.push(<Fragment key={v.key}>{renderView(v, title)}</Fragment>);
    }
    return result;
  }
  function renderView(v: View, parent: string): ReactNode {
    const { props: p, children, tag, chart } = v;
    const label = stringProp(p, "label", "");
    const title = stringProp(p, "title", parent);
    const unit = stringProp(p, "unit", "number");
    const content = () =>
      nodes(
        children,
        title,
        false,
        tag === "tabs" && p.has("defaultValue")
          ? scalar(p.get("defaultValue"))
          : undefined
      );
    const change = (next: Scalar) => {
      if (v.binding) update(new Map(state).set(v.binding, next));
    };
    if (v.drawing) {
      const name = label || stringProp(p, "aria-label", title);

      return createElement(
        tag,
        {
          ...v.drawing,
          ...(tag === "svg" && {
            className: "dil-drawing",
            role: "group",
            "aria-label": name,
          }),
          ...drawingEvents(v, name, commit, setPreview),
        },
        tag === "text"
          ? children.map((x) => stringProp(x.props, "value")).join("")
          : content()
      );
    }
    switch (tag) {
      case "literal":
        return stringProp(p, "value");
      case "row":
      case "box":
      case "grid":
      case "card":
      case "tabs": {
        const columns = Math.max(
          1,
          Math.min(4, Math.round(numberProp(p, "columns", 2)))
        );
        const gap = Math.max(0, Math.min(6, numberProp(p, "gap", 2)));
        return (
          <div
            className={"dil-box dil-" + tag}
            data-columns={columns}
            style={{ gap: gap * 4 }}
          >
            {p.has("title") && (
              <Text as="p" font="main-ui-action">
                {title}
              </Text>
            )}
            {content()}
          </div>
        );
      }
      case "list":
        return (
          <ul className="list-disc pl-5 font-main-ui-body">{content()}</ul>
        );
      case "item":
        return <li>{content()}</li>;
      case "divider":
        return <hr className="border-border-01" />;
      case "strong":
      case "em":
        return createElement(tag, null, content());
      case "br":
        return <br />;
      case "text":
      case "heading":
        if (
          children.some(
            (child) => !["literal", "strong", "em", "br"].includes(child.tag)
          )
        )
          return <div className="dil-box font-main-ui-body">{content()}</div>;
        return (
          <Text
            as="p"
            font={tag === "heading" ? "main-content-emphasis" : "main-ui-body"}
            wordWrap="wrap-anywhere"
          >
            {richNodes(content())}
          </Text>
        );
      case "badge":
        return (
          <span className="dil-badge" data-tone={stringProp(p, "tone", "blue")}>
            {children.length ? content() : label || stringProp(p, "value", "")}
          </span>
        );
      case "detail": {
        const key = "detail:" + v.key;
        return (
          <AnswerDisclosure
            label={label || title}
            open={state.get(key) === true}
            onOpenChange={(next) => update(new Map(state).set(key, next))}
          >
            <div className="dil-box">{content()}</div>
          </AnswerDisclosure>
        );
      }
      case "button": {
        const name =
          label || children.map((x) => stringProp(x.props, "value")).join("");
        if (v.send !== undefined)
          return (
            <SendButton
              label={name}
              message={v.send}
              streaming={open}
              onSend={() => v.click && commit(v.click)}
            />
          );
        return (
          <Button
            size="sm"
            prominence="secondary"
            onClick={() => commit(v.click ?? [])}
          >
            {name}
          </Button>
        );
      }
      case "metric": {
        const metric = p.get("value");
        return (
          <div
            className="dil-metric"
            aria-live="polite"
            data-tone={stringProp(p, "tone", "")}
          >
            <div className="text-text-03">{label}</div>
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
              color="blue"
              value={Math.min(max, Math.max(0, value))}
              max={max}
            />
          </div>
        );
      }
      case "timeline":
        return (
          <Playback
            label={label}
            min={numberProp(p, "min")}
            max={numberProp(p, "max")}
            step={numberProp(p, "step", 1)}
            duration={numberProp(p, "duration")}
            value={numberProp(p, "value")}
            display={format(numberProp(p, "value"), unit)}
            onChange={change}
            busy={computed?.pending ?? false}
            epoch={epoch}
          />
        );
      case "slider": {
        const n = numberProp(p, "value"),
          text = format(n, unit);
        return (
          <div className="calculator-controls">
            <div>
              <Text font="main-ui-action">{label}</Text>
              <InputSlider
                hideLabels
                aria-label={label}
                formatValue={() => text}
                min={numberProp(p, "min")}
                max={numberProp(p, "max")}
                step={numberProp(p, "step", 1)}
                value={n}
                onValueChange={change}
              />
              <span className="calculator-value font-main-ui-action">
                {text}
              </span>
            </div>
          </div>
        );
      }
      case "toggle":
        return (
          <label className="answer-choice">
            <Text font="main-ui-action">{label}</Text>
            <InputSwitch
              aria-label={label}
              checked={p.get("value") === true}
              onCheckedChange={change}
            />
          </label>
        );
      case "input":
        return (
          <div className="answer-choice" role="group" aria-label={label}>
            <Text font="main-ui-action">{label}</Text>
            <Field
              label={label}
              type={stringProp(p, "type", "text")}
              value={scalar(p.get("value"))}
              min={p.has("min") ? numberProp(p, "min") : undefined}
              max={p.has("max") ? numberProp(p, "max") : undefined}
              placeholder={stringProp(p, "placeholder", "")}
              onChange={change}
            />
          </div>
        );
      case "select":
      case "choose": {
        const options = array(p.get("options")).map(scalar);
        const values = array(p.get("values")).map(scalar);
        const selected = String(values.indexOf(scalar(p.get("value"))));
        const pick = (x: string) => change(scalar(values[Number(x)]));
        const dropdown = options.length > 4 || options.join("").length > 44;
        return (
          <div className="answer-choice">
            <Text font="main-ui-action">{label}</Text>
            {dropdown ? (
              <InputSingleSelect
                placeholder={label || title}
                aria-label={label || title}
                defaultOption={selected}
                value={selected}
                options={options.map((o, i) => ({
                  title: String(o),
                  value: String(i),
                }))}
                onValueChange={pick}
              />
            ) : (
              <Tabs variant="pill" value={selected} onValueChange={pick}>
                <Tabs.List enableScrollArrows aria-label={label || title}>
                  {options.map((o, i) => (
                    <Tabs.Trigger value={String(i)} key={i}>
                      {String(o)}
                    </Tabs.Trigger>
                  ))}
                </Tabs.List>
              </Tabs>
            )}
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
            {notice("unavailable")}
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
          <Gantt
            title={title}
            gantt={v.gantt}
            format={(n) => format(n, unit)}
          />
        );
      case "donut":
      case "pie":
        if (!v.donut) throw Error();
        return (
          <Donut
            title={label || title}
            donut={v.donut}
            format={(n) => format(n, unit)}
            percent={(n) => format(Math.round(n * 10) / 10, "percent")}
          />
        );
      case "funnel":
        if (!v.funnel) throw Error();
        return (
          <Funnel
            title={label || title}
            funnel={v.funnel}
            format={(n) => format(n, unit)}
            step={(n) => t("ofPrevious", { percent: format(n, "percent") })}
          />
        );
      default:
        throw Error("Unsupported layout");
    }
  }
  const reset = (
    <Button
      icon={SvgRefreshCw}
      prominence="tertiary"
      size="sm"
      aria-label={t("reset")}
      tooltip={t("reset")}
      onClick={() => {
        interrupt((n) => n + 1);
        setPreview(null);
        update(new Map());
      }}
    />
  );
  let title = "",
    body: ReactNode;
  try {
    if (open && !streaming) throw Error();
    if (scripted && !open && !computed)
      return (
        <div
          className="h-14 rounded-12 bg-background-tint-01"
          aria-busy="true"
        />
      );
    if (computed?.output === null) throw Error("Computation failed");
    const syntax = computed
      ? undefined
      : parse(scripted ? source.slice(0, firstComputation) : source, open);
    const { views, suspect } = syntax
      ? evaluateDil(syntax, current, current.size ? "" : question, open)
      : (computed?.output ?? { views: [], suspect: false });
    if (
      suspect ||
      (syntax &&
        current.size &&
        evaluateDil(syntax, new Map(), question, open).suspect)
    ) {
      return (
        <div
          role="alert"
          data-answer-scale-warning=""
          className="not-prose my-3 rounded-12 bg-theme-amber-01 p-3"
        >
          {t("scaleWarning")} {t("scaleHelp")}
          {state.size > 0 && reset}
        </div>
      );
    }
    const card = views[0];
    if (card?.tag !== "card" || views.length !== 1) throw Error();
    title = stringProp(card.props, "title", widget("label"));
    body = nodes(card.children, title, true);
  } catch {
    if (open && streaming)
      return (
        <div
          className="h-14 rounded-12 bg-background-tint-01"
          aria-busy="true"
        />
      );
    return (
      <div className="not-prose answer-incomplete">
        {state.size > 0 && reset}
        <div className="dil-header text-text-03 font-main-ui-body">
          <span className="grow">{notice("unavailable")}</span>
          <Button
            icon={SvgCode}
            size="sm"
            prominence="tertiary"
            aria-expanded={inspect}
            onClick={() => setInspect(!inspect)}
          >
            {t("source")}
          </Button>
        </div>
        {inspect && <pre className="max-h-64 overflow-auto">{source}</pre>}
      </div>
    );
  }
  return (
    <div
      className="not-prose answer-calculator dil-answer font-main-ui-body"
      aria-busy={computed?.pending}
      data-chat-find-ignore
      role="group"
      aria-label={title}
    >
      <div className="dil-header">
        <SvgBarChart className="size-4 shrink-0 stroke-theme-blue-05" />
        <span className="font-main-content-emphasis grow">{title}</span>
        {reset}
        <Button
          icon={inspect ? SvgEye : SvgCode}
          size="sm"
          prominence="tertiary"
          aria-label={t(inspect ? "preview" : "source")}
          onClick={() => setInspect(!inspect)}
        />
      </div>
      {inspect ? <pre className="max-h-80 overflow-auto">{source}</pre> : body}
    </div>
  );
}
