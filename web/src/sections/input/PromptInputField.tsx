"use client";

import { useField } from "formik";
import PromptInput, {
  type PromptInputProps,
} from "@/sections/input/PromptInput";

export interface PromptInputFieldProps extends Omit<
  PromptInputProps,
  "value" | "onChange" | "mentions"
> {
  name: string;
}

/** `PromptInput` for a Formik text field. The field keeps only the text, so
 * each pick is its `/name` in the text. */
export default function PromptInputField({
  name,
  onBlur,
  variant,
  ...props
}: PromptInputFieldProps) {
  const [field, meta, helpers] = useField<string | null | undefined>(name);
  const hasError = meta.touched && meta.error;
  return (
    <PromptInput
      {...props}
      id={props.id ?? name}
      value={field.value ?? ""}
      onChange={(text) => void helpers.setValue(text)}
      onBlur={() => {
        void helpers.setTouched(true);
        onBlur?.();
      }}
      variant={
        variant === "disabled" || variant === "readOnly"
          ? variant
          : hasError
            ? "error"
            : variant
      }
    />
  );
}
