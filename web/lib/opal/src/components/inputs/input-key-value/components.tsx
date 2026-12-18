"use client";

import React, {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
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

type KeyValueLayout = "equal" | "key-wide";
type KeyValueValueType = "text" | "password";

const LIST_GRID_COLS: Record<KeyValueLayout, string> = {
  equal: "grid-cols-[1fr_1fr_2.25rem]",
  "key-wide": "grid-cols-[3fr_2fr_2.25rem]",
};

const PAIR_GRID_COLS: Record<KeyValueLayout, string> = {
  equal: "grid-cols-[1fr_1fr]",
  "key-wide": "grid-cols-[3fr_2fr]",
};

/** What a caller can set on one of the two fields of an `InputKeyValue`. */
interface KeyValueFieldProps {
  ref?: React.Ref<HTMLInputElement>;
  "data-label"?: string;
  /** The field's name when the pair shows no titles. */
  "aria-label"?: string;
  onBlur?: React.FocusEventHandler<HTMLInputElement>;
}

interface KeyValueFieldsProps {
  item: KeyValue;
  onChange: (next: KeyValue) => void;
  keyPlaceholder?: string;
  valuePlaceholder?: string;
  valueType: KeyValueValueType;
  error?: KeyValueError;
  keyLabel: string;
  valueLabel: string;
  keyProps?: KeyValueFieldProps;
  valueProps?: KeyValueFieldProps;
}

/** The key field and the value field of one pair, as two grid cells. */
function KeyValueFields({
  item,
  onChange,
  keyPlaceholder,
  valuePlaceholder,
  valueType,
  error,
  keyLabel,
  valueLabel,
  keyProps,
  valueProps,
}: KeyValueFieldsProps) {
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
          {...keyProps}
          placeholder={keyPlaceholder}
          variant={error?.key ? "error" : undefined}
          value={item.key}
          onChange={(e) => updateItem({ ...item, key: e.target.value })}
          aria-label={keyLabel}
          aria-invalid={!!error?.key}
        />
        {error?.key && <InputErrorText>{error.key}</InputErrorText>}
      </div>
      <div className="flex flex-col gap-y-0.5">
        <ValueInput
          {...valueProps}
          key={credential.revision}
          placeholder={valuePlaceholder}
          variant={error?.value ? "error" : undefined}
          value={item.value}
          onChange={(e) => updateItem({ ...item, value: e.target.value })}
          aria-label={valueLabel}
          aria-invalid={!!error?.value}
        />
        {error?.value && <InputErrorText>{error.value}</InputErrorText>}
      </div>
    </>
  );
}

interface KeyValueListItemProps {
  item: KeyValue;
  onChange: (next: KeyValue) => void;
  onRemove: () => void;
  keyPlaceholder?: string;
  valuePlaceholder?: string;
  valueType: KeyValueValueType;
  error?: KeyValueError;
  canRemove: boolean;
  disabled: boolean;
  index: number;
}

function KeyValueListItem({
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
}: KeyValueListItemProps) {
  const strings = useOpalStrings();
  return (
    <>
      <KeyValueFields
        item={item}
        onChange={onChange}
        keyPlaceholder={keyPlaceholder}
        valuePlaceholder={valuePlaceholder}
        valueType={valueType}
        error={error}
        keyLabel={strings.keyValueInput(
          keyPlaceholder || strings.keyValueKey,
          index + 1
        )}
        valueLabel={strings.keyValueInput(
          valuePlaceholder || strings.keyValueValue,
          index + 1
        )}
      />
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

export interface InputKeyValueListProps extends WithoutStyles<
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

  valueType?: KeyValueValueType;

  /** Array of key-value pairs */
  items: KeyValue[];

  /** Callback when items change */
  onChange: (nextItems: KeyValue[]) => void;

  /** Mode: 'line' allows removing all items, 'fixed-line' requires at least one item */
  mode?: "line" | "fixed-line";

  /** Layout: 'equal' - both inputs same width, 'key-wide' - key input is wider (60/40 split) */
  layout?: KeyValueLayout;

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
export function InputKeyValueList({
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
}: InputKeyValueListProps) {
  const disabled = useInputDisabled(disabledProp);
  const strings = useOpalStrings();
  const keyTitle = keyTitleProp ?? strings.keyValueKey;
  const valueTitle = valueTitleProp ?? strings.keyValueValue;
  const addButtonLabel = addButtonLabelProp ?? strings.keyValueAddLine;
  // Row errors and the summary both compare against these translated
  // messages, so the strings stay consistent within a render.
  const emptyKeyMessage = strings.keyValueEmptyKey;
  const duplicateKeyMessage = strings.keyValueDuplicateKey;

  const errors = useMemo((): KeyValueError[] => {
    if (!items || items.length === 0) return [];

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
  }, [items, emptyKeyMessage, duplicateKeyMessage]);

  const hasAnyError = useMemo(() => {
    return errors.some((error) => error.key || error.value);
  }, [errors]);

  const errorMessage = useMemo(() => {
    if (!hasAnyError) return null;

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
  }, [hasAnyError, errors, duplicateKeyMessage, emptyKeyMessage, strings]);

  const onValidationErrorRef = useRef(onValidationError);

  useEffect(() => {
    onValidationErrorRef.current = onValidationError;
  }, [onValidationError]);

  useEffect(() => {
    onValidationErrorRef.current?.(errorMessage);
  }, [errorMessage]);

  const canRemoveItems = mode === "line" || items.length > 1;

  const handleAdd = useCallback(() => {
    onChange([...(items || []), { key: "", value: "" }]);
  }, [onChange, items]);

  const handleRemove = useCallback(
    (index: number) => {
      if (!canRemoveItems && items.length === 1) return;

      const next = (items || []).filter((_, i) => i !== index);
      onChange(next);
    },
    [canRemoveItems, items, onChange]
  );

  const handleItemChange = useCallback(
    (index: number, nextItem: KeyValue) => {
      const next = [...(items || [])];
      next[index] = nextItem;
      onChange(next);
    },
    [items, onChange]
  );

  useEffect(() => {
    if (mode === "fixed-line" && (!items || items.length === 0)) {
      onChange([{ key: "", value: "" }]);
    }
  }, [mode]);

  const gridCols = LIST_GRID_COLS[layout];

  return (
    <InputTooltip tooltip={tooltip}>
      <div
        className="w-full flex flex-col gap-y-2"
        role="group"
        aria-label={strings.keyValueGroup(keyTitle, valueTitle)}
        {...rest}
      >
        <InputRowProvider disabled={disabled} hovered={false}>
          {items && items.length > 0 ? (
            <div className={cn("grid items-start gap-1", gridCols)}>
              <div className="pb-1">
                <Text font="main-ui-action" color="text-05">
                  {keyTitle}
                </Text>
              </div>
              <Text font="main-ui-action" color="text-05">
                {valueTitle}
              </Text>
              <div aria-hidden />

              {items.map((item, index) => (
                <KeyValueListItem
                  key={
                    valueType === "password"
                      ? `${items.length}-${index}`
                      : index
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

export interface InputKeyValueProps extends WithoutStyles<
  Omit<React.HTMLAttributes<HTMLDivElement>, "onChange">
> {
  /** Title for the key column. With neither title, the pair shows no title row. */
  keyTitle?: string;

  /** Title for the value column */
  valueTitle?: string;

  keyPlaceholder?: string;
  valuePlaceholder?: string;

  valueType?: KeyValueValueType;

  /** The pair */
  item: KeyValue;

  /** Callback when the key or the value changes */
  onChange: (next: KeyValue) => void;

  /** Layout: 'equal' - both inputs same width, 'key-wide' - key input is wider (60/40 split) */
  layout?: KeyValueLayout;

  /** A red message under the key field */
  keyError?: string;

  /** A red message under the value field */
  valueError?: string;

  keyProps?: KeyValueFieldProps;
  valueProps?: KeyValueFieldProps;

  /** Disables both fields. */
  disabled?: boolean;

  /** Shown on hover, in any state. A disabled row's reason replaces it. */
  tooltip?: string | RichStr;
}

/**
 * One key/value pair: two titled fields side by side. For a list of pairs
 * that the user adds to and removes from, use `InputKeyValueList`.
 *
 * Inside `InputHorizontal` or `InputVertical`, the row's `disabled` and
 * `disabledTooltip` apply to it too.
 */
export function InputKeyValue({
  keyTitle: keyTitleProp,
  valueTitle: valueTitleProp,
  keyPlaceholder,
  valuePlaceholder,
  valueType = "text",
  item,
  onChange,
  layout = "equal",
  keyError,
  valueError,
  keyProps,
  valueProps,
  disabled: disabledProp,
  tooltip,
  ...rest
}: InputKeyValueProps) {
  const disabled = useInputDisabled(disabledProp);
  const strings = useOpalStrings();
  const hasTitles = keyTitleProp !== undefined || valueTitleProp !== undefined;
  const keyTitle = keyTitleProp ?? strings.keyValueKey;
  const valueTitle = valueTitleProp ?? strings.keyValueValue;
  const keyLabel = keyProps?.["aria-label"] ?? keyTitle;
  const valueLabel = valueProps?.["aria-label"] ?? valueTitle;

  return (
    <InputTooltip tooltip={tooltip}>
      <div
        className={cn("w-full grid items-start gap-1", PAIR_GRID_COLS[layout])}
        role="group"
        aria-label={strings.keyValueGroup(keyLabel, valueLabel)}
        {...rest}
      >
        {hasTitles && (
          <>
            <div className="pb-1">
              <Text font="main-ui-action" color="text-05">
                {keyTitle}
              </Text>
            </div>
            <div className="pb-1">
              <Text font="main-ui-action" color="text-05">
                {valueTitle}
              </Text>
            </div>
          </>
        )}
        <InputRowProvider disabled={disabled} hovered={false}>
          <KeyValueFields
            item={item}
            onChange={onChange}
            keyPlaceholder={keyPlaceholder}
            valuePlaceholder={valuePlaceholder}
            valueType={valueType}
            error={{ key: keyError, value: valueError }}
            keyLabel={keyLabel}
            valueLabel={valueLabel}
            keyProps={keyProps}
            valueProps={valueProps}
          />
        </InputRowProvider>
      </div>
    </InputTooltip>
  );
}
