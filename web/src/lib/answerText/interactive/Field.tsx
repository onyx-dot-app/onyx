import { useId, type ReactNode } from "react";
import {
  InputDatePicker,
  InputNumber,
  InputTypeIn,
  Text,
} from "@opal/components";
import type { Scalar } from "@onyx-ai/dil/expressions";

const pad = (n: number, length = 2) => String(n).padStart(length, "0");

interface FieldProps {
  label: string;
  type: string;
  value: Scalar;
  min?: number;
  max?: number;
  placeholder: string;
  onChange: (value: Scalar) => void;
}

/** A typed answer in a card's form, with its label. A date is `YYYY-MM-DD`, or empty. */
export function Field({
  label,
  type,
  value,
  min,
  max,
  placeholder,
  onChange,
}: FieldProps) {
  const id = useId();
  let field: ReactNode;
  if (type === "number")
    field = (
      <InputNumber
        id={id}
        value={Number(value)}
        // The field takes a minus sign only with a negative `min`.
        min={min ?? Number.MIN_SAFE_INTEGER}
        max={max}
        decimalPlaces={10}
        // A card always reads a number, so a cleared field gets its value back.
        allowEmpty={false}
        onChange={(n) => {
          if (n !== null) onChange(n);
        }}
      />
    );
  else if (type === "date")
    field = (
      <InputDatePicker
        id={id}
        // Local midnight: a date with no time parses as UTC.
        value={value ? new Date(value + "T00:00") : null}
        clearable
        onChange={(d) =>
          onChange(
            d
              ? `${pad(d.getFullYear(), 4)}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
              : ""
          )
        }
      />
    );
  else
    field = (
      <InputTypeIn
        id={id}
        value={String(value)}
        placeholder={placeholder}
        maxLength={500}
        onChange={(event) => onChange(event.target.value)}
      />
    );
  return (
    <div className="answer-choice" role="group" aria-label={label}>
      <label htmlFor={id}>
        <Text font="main-ui-action">{label}</Text>
      </label>
      {field}
    </div>
  );
}
