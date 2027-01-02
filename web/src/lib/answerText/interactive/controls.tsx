import type { ReactNode } from "react";
import {
  InputSingleSelect,
  InputSlider,
  InputSwitch,
  Tabs,
  Text,
} from "@opal/components";
import { array, scalar, type Scalar } from "@onyx-ai/dil/expressions";
import { numberProp, stringProp, type View } from "@onyx-ai/dil/dilRuntime";
import type { AnswerFormat } from "./format";
import { Field } from "./Field";
import { Playback } from "./Playback";

interface ControlOptions {
  title: string;
  format: AnswerFormat;
  onChange: (value: Scalar) => void;
  /** A computation runs with the control's last value. */
  busy: boolean;
  /** Changes when the user acts, which stops a playback. */
  epoch: number;
}

/** A control of a card, or undefined for another view. It throws on a wrong
 * property, so the card calls it in its own render and shows its notice. */
export function renderControl(
  { tag, props: p }: View,
  { title, format, onChange, busy, epoch }: ControlOptions
): ReactNode | undefined {
  const label = stringProp(p, "label", "");
  const unit = stringProp(p, "unit", "number");
  switch (tag) {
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
          onChange={onChange}
          busy={busy}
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
              onValueChange={onChange}
            />
            <span className="calculator-value font-main-ui-action">{text}</span>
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
            onCheckedChange={onChange}
          />
        </label>
      );
    case "input":
      return (
        <Field
          label={label}
          type={stringProp(p, "type", "text")}
          value={scalar(p.get("value"))}
          min={p.has("min") ? numberProp(p, "min") : undefined}
          max={p.has("max") ? numberProp(p, "max") : undefined}
          placeholder={stringProp(p, "placeholder", "")}
          onChange={onChange}
        />
      );
    case "select":
    case "choose": {
      const options = array(p.get("options")).map(scalar);
      const values = array(p.get("values")).map(scalar);
      const selected = String(values.indexOf(scalar(p.get("value"))));
      const pick = (x: string) => onChange(scalar(values[Number(x)]));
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
    default:
      return undefined;
  }
}
