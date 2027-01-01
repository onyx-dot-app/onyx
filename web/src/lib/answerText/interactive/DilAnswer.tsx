"use client";
import {
  createElement,
  useEffect,
  useMemo,
  Fragment,
  useState,
  useContext,
  type ReactNode,
} from "react";
import { useTranslations } from "next-intl";
import { richNodes } from "@opal/utils";
import { Button, Tabs, Text } from "@opal/components";
import { SvgBarChart, SvgCode, SvgEye, SvgRefreshCw } from "@opal/icons";
import { useAnswerFormat } from "./format";
import "./calculator.css";
import { AnswerQuestion, BlockOffset, DilState } from "./state";
import { scalar, type Scalar } from "@onyx-ai/dil/expressions";
import { createDilParser, findComputation } from "@onyx-ai/dil/dilParser";
import {
  evaluateDil,
  numberProp,
  stringProp,
  type View,
} from "@onyx-ai/dil/dilRuntime";
import { useComputation } from "./useComputation";
import { AnswerDisclosure } from "./AnswerDisclosure";
import { SendButton } from "./SendButton";
import { renderControl } from "./controls";
import { renderPart } from "./parts";
import { drawingEvents } from "./drawingEvents";
import type { Changes } from "@onyx-ai/dil/events";
import "./dil.css";

function Failure({ onFailure }: Pick<DilAnswerProps, "onFailure">) {
  useEffect(() => onFailure?.(), [onFailure]);
  return null;
}
interface DilAnswerProps {
  source: string;
  open: boolean;
  streaming: boolean;
  offset: number;
  /** The card cannot show, before any change by the user. */
  onFailure?: () => void;
}
export function DilAnswer({
  source,
  open,
  streaming,
  offset,
  onFailure,
}: DilAnswerProps) {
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
  const firstComputation = useMemo(() => findComputation(source), [source]);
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
  const pending = computed?.pending ?? false;
  // One click can reach the handlers of two nested shapes before a render.
  function update(changes: Changes, keep = true) {
    setState((previous) => {
      const next = new Map([...(keep ? previous : []), ...changes]);
      memory?.set(position, next);
      return next;
    });
  }
  function commit(changes: Changes) {
    interrupt((n) => n + 1);
    // A shape's hover preview must not cover what its click chose.
    setPreview(null);
    update(changes);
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
        onValueChange={(v) => update([[id, Number(v)]])}
        gap={3}
      >
        <Tabs.List aria-label={title}>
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
                  as="p"
                  font="main-ui-body"
                  color="text-03"
                  wordWrap="wrap-anywhere"
                >
                  {stringProp(fact.props, "label", "")}
                </Text>
                <Text as="p" font="main-content-emphasis">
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
    const { children, tag } = v;
    // While a computation runs, `v` has the control's previous value. The
    // user's own change shows at once, or the next key press would undo it.
    const changed = pending && v.binding ? current.get(v.binding) : undefined;
    const p =
      changed === undefined ? v.props : new Map(v.props).set("value", changed);
    const label = stringProp(p, "label", "");
    const title = stringProp(p, "title", parent);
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
      if (v.binding) update([[v.binding, next]]);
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
          ...drawingEvents(v, name, commit, setPreview, {
            pending,
            current,
          }),
        },
        content()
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
          Math.min(6, Math.round(numberProp(p, "columns", 2)))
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
          <ul className="list-disc ps-5 font-main-ui-body">{content()}</ul>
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
            onOpenChange={(next) => update([[key, next]])}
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
              waits={open || pending}
              onSend={() => v.click && commit(v.click)}
            />
          );
        return (
          <Button
            size="sm"
            prominence="secondary"
            // Its changes come from values before the user's last change.
            disabled={pending}
            onClick={() => commit(v.click ?? [])}
          >
            {name}
          </Button>
        );
      }
      default:
        return (
          renderControl(
            { ...v, props: p },
            {
              title,
              format,
              onChange: change,
              busy: pending,
              epoch,
            }
          ) ??
          renderPart(v, {
            title,
            format,
            t,
            unavailable: notice("unavailable"),
          })
        );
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
        update([], false);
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
          data-chat-find-ignore
          className="not-prose my-3 rounded-12 bg-theme-amber-01 p-3"
        >
          {t("scaleWarning")}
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
      <div className="not-prose answer-incomplete" data-chat-find-ignore>
        {state.size > 0 ? reset : <Failure onFailure={onFailure} />}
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
      aria-busy={pending}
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
