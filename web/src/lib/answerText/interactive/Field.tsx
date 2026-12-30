import { InputDatePicker, InputNumber, InputTypeIn } from "@opal/components";
import type { Scalar } from "@onyx-ai/dil/expressions";

const pad = (n: number) => String(n).padStart(2, "0");

interface FieldProps {
  label: string;
  type: string;
  value: Scalar;
  min?: number;
  max?: number;
  placeholder: string;
  onChange: (value: Scalar) => void;
}

/** A typed answer in a card's form. A date is `YYYY-MM-DD`, or empty. */
export function Field({
  label,
  type,
  value,
  min,
  max,
  placeholder,
  onChange,
}: FieldProps) {
  if (type === "number")
    return (
      <InputNumber
        value={Number(value)}
        min={min}
        max={max}
        onChange={(n) => {
          if (n !== null) onChange(n);
        }}
      />
    );
  if (type === "date")
    return (
      <InputDatePicker
        // Local midnight: a date with no time parses as UTC.
        value={value ? new Date(value + "T00:00") : null}
        clearable
        onChange={(d) =>
          onChange(
            d
              ? `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
              : ""
          )
        }
      />
    );
  return (
    <InputTypeIn
      aria-label={label}
      value={String(value)}
      placeholder={placeholder}
      maxLength={500}
      onChange={(event) => onChange(event.target.value)}
    />
  );
}
