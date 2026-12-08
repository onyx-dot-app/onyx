"use client";

/**
 * KeyValueInput - A comprehensive key-value pair input component
 *
 * Features:
 * - Two modes: 'line' (can remove all) and 'fixed-line' (minimum 1 item)
 * - Built-in validation for duplicate keys and empty keys
 * - Full accessibility with ARIA support
 * - Integrates with Formik, FormField, and custom form libraries
 * - Inline error display with danger-colored borders
 *
 * @example Basic Usage
 * ```tsx
 * const [items, setItems] = useState([{ key: "API_KEY", value: "value" }]);
 *
 * <KeyValueInput
 *   keyTitle="Variable Name"
 *   valueTitle="Value"
 *   items={items}
 *   onChange={setItems}
 *   mode="line"
 * />
 * ```
 *
 * @example With Formik Integration
 * ```tsx
 * <Formik initialValues={{ envVars: [] }}>
 *   {({ values, setFieldValue, setFieldError }) => (
 *     <FormField state={errors.envVars ? "error" : "idle"}>
 *       <FormField.Label>Environment Variables</FormField.Label>
 *       <FormField.Control asChild>
 *         <KeyValueInput
 *           keyTitle="Variable Name"
 *           valueTitle="Value"
 *           items={values.envVars}
 *           onChange={(items) => setFieldValue("envVars", items)}
 *           onValidationError={(error) => {
 *             if (error) {
 *               setFieldError("envVars", error);
 *             } else {
 *               setFieldError("envVars", undefined);
 *             }
 *           }}
 *         />
 *       </FormField.Control>
 *     </FormField>
 *   )}
 * </Formik>
 * ```
 *
 * @example With Local Error State
 * ```tsx
 * const [error, setError] = useState<string | null>(null);
 *
 * <FormField state={error ? "error" : "idle"}>
 *   <FormField.Label>Headers</FormField.Label>
 *   <FormField.Control asChild>
 *     <KeyValueInput
 *       keyTitle="Header"
 *       valueTitle="Value"
 *       items={headers}
 *       onChange={setHeaders}
 *       onValidationError={setError}
 *     />
 *   </FormField.Control>
 * </FormField>
 * ```
 */

import React, { useState } from "react";
import { cn } from "@opal/utils";
import { InputPasswordTypeIn, InputTypeIn } from "@opal/components";
import { Button, EmptyMessageCard } from "@opal/components";
import type { RichStr, WithoutStyles } from "@opal/types";
import {
  InputRowProvider,
  InputTooltip,
  useInputDisabled,
} from "@opal/components/inputs/disabled";
import { Text } from "@opal/components/text/components";
import { useOpalStrings } from "@opal/strings";
import { InputErrorText } from "@opal/layouts";
import { SvgMinusCircle, SvgPlusCircle } from "@opal/icons";

export type KeyValue = { key: string; value: string };

type KeyValueError = {
  key?: string;
  value?: string;
};

/*
 * CSS Grid is used instead of flexbox so that the key column, value column,
 * and remove button stay perfectly aligned across every row — including the
 * header titles. With flex + width restrictions each row is laid out
 * independently, so columns can drift when content (e.g. validation errors)
 * causes one cell to grow. Grid's shared column tracks prevent that.
 */
const GRID_COLS = {
  equal: "grid-cols-[1fr_1fr_2.25rem]",
  "key-wide": "grid-cols-[3fr_2fr_2.25rem]",
} as const;

interface KeyValueInputItemProps {
  item: KeyValue;
  onChange: (next: KeyValue) => void;
  onRemove: () => void;
  keyPlaceholder?: string;
  valuePlaceholder?: string;
  valueType: NonNullable<KeyValueInputProps["valueType"]>;
  error?: KeyValueError;
  canRemove: boolean;
  disabled: boolean;
  index: number;
}

function KeyValueInputItem({
  item,
  onChange,
  onRemove,
  keyPlaceholder,
  valuePlaceholder,
  valueType,
  error,
  canRemove,
  disabled,
  index,
}: KeyValueInputItemProps) {
  const strings = useOpalStrings();
  const [credential, setCredential] = useState({ ...item, revision: 0 });
  if (
    valueType === "password" &&
    (credential.key !== item.key || credential.value !== item.value)
  ) {
    setCredential({ ...item, revision: credential.revision + 1 });
  }
  function updateItem(next: KeyValue) {
    if (valueType === "password") {
      setCredential({ ...next, revision: credential.revision });
    }
    onChange(next);
  }
  const ValueInput =
    valueType === "password" ? InputPasswordTypeIn : InputTypeIn;
  return (
    <>
      <div className="flex flex-col gap-y-0.5">
        <InputTypeIn
          placeholder={keyPlaceholder}
          value={item.key}
          onChange={(e) => updateItem({ ...item, key: e.target.value })}
          aria-label={strings.keyValueInput(
            keyPlaceholder || strings.keyValueKey,
            index + 1
          )}
          aria-invalid={!!error?.key}
        />
        {error?.key && <InputErrorText>{error.key}</InputErrorText>}
      </div>
      <div className="flex flex-col gap-y-0.5">
        <ValueInput
          key={credential.revision}
          placeholder={valuePlaceholder}
          value={item.value}
          onChange={(e) => updateItem({ ...item, value: e.target.value })}
          aria-label={strings.keyValueInput(
            valuePlaceholder || strings.keyValueValue,
            index + 1
          )}
          aria-invalid={!!error?.value}
        />
        {error?.value && <InputErrorText>{error.value}</InputErrorText>}
      </div>
      <Button
        disabled={!canRemove || disabled}
        prominence="tertiary"
        icon={SvgMinusCircle}
        onClick={onRemove}
        aria-label={strings.keyValueRemovePair(
          keyPlaceholder || strings.keyValuePairFallback,
          index + 1
        )}
      />
    </>
  );
}

export interface KeyValueInputProps extends WithoutStyles<
  Omit<React.HTMLAttributes<HTMLDivElement>, "onChange">
> {
  /** Title for the key column */
  keyTitle?: string;

  /** Title for the value column */
  valueTitle?: string;

  /** Placeholder for the key input */
  keyPlaceholder?: string;

  /** Placeholder for the value input */
  valuePlaceholder?: string;

  valueType?: "text" | "password";

  /** Array of key-value pairs */
  items: KeyValue[];

  /** Callback when items change */
  onChange: (nextItems: KeyValue[]) => void;

  /** Mode: 'line' allows removing all items, 'fixed-line' requires at least one item */
  mode?: "line" | "fixed-line";

  /** Layout: 'equal' - both inputs same width, 'key-wide' - key input is wider (60/40 split) */
  layout?: "equal" | "key-wide";

  /** Callback to handle validation errors - integrates with Formik or custom error handling. Called with error message when invalid, null when valid */
  onValidationError?: (errorMessage: string | null) => void;

  /** Custom label for the add button (defaults to "Add Line") */
  addButtonLabel?: string;

  /** Disables every field and the add and remove buttons. */
  disabled?: boolean;

  /** Shown on hover, in any state. A disabled row's reason replaces it. */
  tooltip?: string | RichStr;
}

/**
 * Inside `InputHorizontal` or `InputVertical`, the row's `disabled` and
 * `disabledTooltip` apply to it too. The reason shows on the whole group,
 * not on each field.
 */
export default function KeyValueInput({
  keyTitle: keyTitleProp,
  valueTitle: valueTitleProp,
  keyPlaceholder,
  valuePlaceholder,
  valueType = "text",
  items = [],
  onChange,
  mode = "line",
  layout = "equal",
  onValidationError,
  addButtonLabel: addButtonLabelProp,
  disabled: disabledProp,
  tooltip,
  ...rest
}: KeyValueInputProps) {
  const disabled = useInputDisabled(disabledProp);
  const strings = useOpalStrings();
  const keyTitle = keyTitleProp ?? strings.keyValueKey;
  const valueTitle = valueTitleProp ?? strings.keyValueValue;
  const addButtonLabel = addButtonLabelProp ?? strings.keyValueAddLine;
  // Row errors and the summary both compare against these translated
  // messages, so the strings stay consistent within a render.
  const emptyKeyMessage = strings.keyValueEmptyKey;
  const duplicateKeyMessage = strings.keyValueDuplicateKey;

  // Fixed-line mode always shows at least one row; it reaches the caller
  // with the first edit.
  const rows: KeyValue[] =
    mode === "fixed-line" && items.length === 0
      ? [{ key: "", value: "" }]
      : items;

  // Validation logic
  function validate(items: KeyValue[]): KeyValueError[] {
    if (items.length === 0) return [];

    const errorsList: KeyValueError[] = items.map(() => ({}));
    const keyCount = new Map<string, number[]>();

    items.forEach((item, index) => {
      // Validate empty keys
      if (item.key.trim() === "" && item.value.trim() !== "") {
        const error = errorsList[index];
        if (error) {
          error.key = emptyKeyMessage;
        }
      }

      // Track key occurrences for duplicate validation
      if (item.key.trim() !== "") {
        const existing = keyCount.get(item.key) || [];
        existing.push(index);
        keyCount.set(item.key, existing);
      }
    });

    // Validate duplicate keys
    keyCount.forEach((indices, key) => {
      if (indices.length > 1) {
        indices.forEach((index) => {
          const error = errorsList[index];
          if (error) {
            error.key = duplicateKeyMessage;
          }
        });
      }
    });

    return errorsList;
  }

  // The error message for external form libraries (Formik, etc.)
  function summarize(errors: KeyValueError[]): string | null {
    if (!errors.some((error) => error.key || error.value)) return null;

    const errorCount = errors.filter((e) => e.key || e.value).length;
    const duplicateCount = errors.filter(
      (e) => e.key === duplicateKeyMessage
    ).length;
    const emptyCount = errors.filter((e) => e.key === emptyKeyMessage).length;

    if (duplicateCount > 0) {
      return strings.keyValueDuplicateSummary(duplicateCount);
    } else if (emptyCount > 0) {
      return strings.keyValueEmptySummary(emptyCount);
    }
    return strings.keyValueValidationSummary(errorCount);
  }

  const errors = validate(rows);
  const errorMessage = summarize(errors);

  // Each edit tells the caller when the validation message changes.
  function commit(next: KeyValue[]) {
    onChange(next);
    const nextMessage = summarize(validate(next));
    if (nextMessage !== errorMessage) onValidationError?.(nextMessage);
  }

  const canRemoveItems = mode === "line" || rows.length > 1;

  function handleAdd() {
    commit([...rows, { key: "", value: "" }]);
  }

  function handleRemove(index: number) {
    if (!canRemoveItems && rows.length === 1) return;
    commit(rows.filter((_, i) => i !== index));
  }

  function handleItemChange(index: number, nextItem: KeyValue) {
    const next = [...rows];
    next[index] = nextItem;
    commit(next);
  }

  const gridCols = GRID_COLS[layout];

  return (
    <InputTooltip tooltip={tooltip}>
      <div
        className="w-full flex flex-col gap-y-2"
        role="group"
        aria-label={strings.keyValueGroup(keyTitle, valueTitle)}
        {...rest}
      >
        {/* The fields read `disabled` from here; the row's reason shows once,
          on the group, not on each field. */}
        <InputRowProvider disabled={disabled} hovered={false}>
          {rows.length > 0 ? (
            <div className={cn("grid items-start gap-1", gridCols)}>
              {/*
            # NOTE (@raunakab)
            We add this space below the "title"-row to add some breathing room between the titles and the key-value items.
            Since we're using a `grid` template, the padding below *one* item in a row applies additional height to *all* items in that row.
          */}
              <div className="pb-1">
                <Text font="main-ui-action" color="text-05">
                  {keyTitle}
                </Text>
              </div>
              <Text font="main-ui-action" color="text-05">
                {valueTitle}
              </Text>
              <div aria-hidden />

              {rows.map((item, index) => (
                <KeyValueInputItem
                  key={
                    valueType === "password" ? `${rows.length}-${index}` : index
                  }
                  item={item}
                  onChange={(next) => handleItemChange(index, next)}
                  onRemove={() => handleRemove(index)}
                  keyPlaceholder={keyPlaceholder}
                  valuePlaceholder={valuePlaceholder}
                  valueType={valueType}
                  error={errors[index]}
                  canRemove={canRemoveItems}
                  disabled={disabled}
                  index={index}
                />
              ))}
            </div>
          ) : (
            <EmptyMessageCard
              title={strings.keyValueEmpty}
              padding={2}
              sizePreset="secondary"
            />
          )}
        </InputRowProvider>

        <Button
          prominence="secondary"
          disabled={disabled}
          onClick={handleAdd}
          icon={SvgPlusCircle}
          aria-label={strings.keyValueAddPair(keyTitle, valueTitle)}
          type="button"
        >
          {addButtonLabel}
        </Button>
      </div>
    </InputTooltip>
  );
}
