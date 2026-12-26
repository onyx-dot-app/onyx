"use client";

import { Section } from "@opal/layouts";
import { useField } from "formik";
import { useTranslations } from "next-intl";
import { InputTypeIn, type InputTypeInProps } from "@opal/components";
import { Button } from "@opal/components";
import { SvgMinusCircle } from "@opal/icons";
import { useOnChangeEvent, useOnBlurEvent } from "@/hooks/formHooks";

export interface InputTypeInElementFieldProps extends Omit<
  InputTypeInProps,
  "value"
> {
  name: string;
  onRemove?: () => void;
}

export default function InputTypeInElementField({
  name,
  onRemove,
  onChange: onChangeProp,
  onBlur: onBlurProp,
  ...inputProps
}: InputTypeInElementFieldProps) {
  const t = useTranslations("common.inputElement");
  const [field, meta] = useField(name);
  const onChange = useOnChangeEvent(name, onChangeProp);
  const onBlur = useOnBlurEvent(name, onBlurProp);
  const hasError = meta.touched && meta.error;
  const isEmpty = !field.value || field.value.trim() === "";
  const isNonEditable =
    inputProps.variant === "disabled" || inputProps.variant === "readOnly";

  return (
    <Section flexDirection="row" gap={1}>
      <InputTypeIn
        {...inputProps}
        id={name}
        name={name}
        value={field.value ?? ""}
        onChange={onChange}
        onBlur={onBlur}
        variant={
          isNonEditable
            ? inputProps.variant
            : hasError
              ? "error"
              : inputProps.variant
        }
      />
      <Button
        disabled={!onRemove || isEmpty}
        icon={SvgMinusCircle}
        prominence="tertiary"
        onClick={onRemove}
        tooltip={t("removeButton.tooltip")}
      />
    </Section>
  );
}
