import {
  useFormContext,
  type Control,
  type FieldValues,
} from "react-hook-form";

export function useFieldController<TFieldValues extends FieldValues>(
  explicit?: Control<TFieldValues>,
): Control<TFieldValues> {
  const context = useFormContext<TFieldValues>();
  const control = explicit ?? context?.control;
  if (!control) {
    throw new Error(
      "A form field needs a `control` prop or a <FormProvider> ancestor.",
    );
  }
  return control;
}
