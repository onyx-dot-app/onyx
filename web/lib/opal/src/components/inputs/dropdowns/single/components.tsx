"use client";

/**
 * SingleSelectField — the single-arity implementation behind the family's two
 * public components. Internal to Opal; app code uses `InputSingleSelect`
 * (button trigger) or `InputSingleComboBox` (type-in trigger).
 *
 * An input-shaped trigger on `@opal/Dropdown`: the list, its keyboard,
 * search, groups and folding are the dropdown's; this file owns the field,
 * the value and what a pick means.
 *
 * - `trigger="type-in"` (ComboBox): typing filters the option set.
 *   `mode="closed"` permits only option values; `mode="open"` also commits
 *   the raw text via the create row.
 * - `trigger="button"` (Select): nothing to type; a second click closes it.
 *
 * Either opens on click, Enter or ArrowDown, and a ComboBox on typing too.
 * Focus alone never opens the list, so tabbing through a form passes by.
 *
 * Re-picking the selected option unselects it. A Select may carry a
 * `defaultOption`, and then never reads as empty: an empty value resolves to
 * it and re-picking any option is a no-op, like a native `<select>`. A
 * ComboBox takes none: its text is the filter, and a default would pre-fill
 * it with a label the user never chose. `aria-label` names the field for
 * assistive technology, and falls back to `placeholder`.
 *
 * With no options a ComboBox degrades to a plain input.
 */

import "@opal/components/inputs/dropdowns/single/styles.css";
import React, { useContext, useMemo, useState, useId, useEffect } from "react";
import { useOpalStrings } from "@opal/strings";
import { InputTypeIn } from "@opal/components";
import { FieldContext } from "@opal/form";
import { FieldMessage } from "@opal/form";
import { Dropdown } from "@opal/components/dropdown/components";
import { useDropdownContext } from "@opal/components/dropdown/context";
import type {
  DropdownItem,
  DropdownOption,
} from "@opal/components/dropdown/types";
import { SelectChevron } from "@opal/components/inputs/dropdowns/SelectChevron";
import {
  flattenOptions,
  toDropdownItems,
} from "@opal/components/inputs/dropdowns/utils";
import { useValidation } from "./validation";
import type { SingleSelectFieldProps } from "../types";
import type { WithoutStyles } from "@opal/types";
import { useInputDisabled } from "@opal/components/inputs/disabled";

/**
 * Inside `InputHorizontal` or `InputVertical`, the row's `disabled` and
 * `disabledTooltip` apply to it too. The trigger `InputTypeIn` shows
 * `tooltip`.
 */
function SingleSelectField(props: WithoutStyles<SingleSelectFieldProps>) {
  const disabled = useInputDisabled(props.disabled);
  const fieldContext = useContext(FieldContext);
  const autoId = useId();
  const fieldId = fieldContext?.baseId || props.name || `combo-box-${autoId}`;
  return (
    <Dropdown id={fieldId} disabled={disabled} tabKey="walk">
      <SingleSelectFieldInner
        {...props}
        disabled={disabled}
        fieldId={fieldId}
      />
    </Dropdown>
  );
}

function SingleSelectFieldInner({
  fieldId,
  value,
  onChange,
  onValueChange,
  options: optionsProp,
  trigger,
  mode = "closed",
  defaultOption,
  disabled = false,
  placeholder,
  "aria-label": ariaLabel,
  isError: externalIsError,
  onValidationError,
  name,
  searchIcon = false,
  rightChildren,
  separatorLabel,
  showOtherOptions = false,
  dropdownMaxHeight,
  search = false,
  onSearchChange,
  onReachEnd,
  ...rest
}: WithoutStyles<SingleSelectFieldProps> & { fieldId: string }) {
  const typeIn = trigger === "type-in";
  const strict = !typeIn || mode !== "open";
  const options = useMemo(() => flattenOptions(optionsProp), [optionsProp]);
  const effectiveValue = value || defaultOption || "";
  const strings = useOpalStrings();
  const {
    isOpen,
    setIsOpen,
    highlightedIndex,
    setHighlightedIndex,
    setIsKeyboardNav,
    focusTrigger,
    floatingRef,
  } = useDropdownContext();

  const selectedOption = options.find((opt) => opt.value === effectiveValue);
  const selectedLabel = !effectiveValue
    ? ""
    : (selectedOption?.title ?? (strict ? "" : effectiveValue));

  useEffect(() => {
    if (
      process.env.NODE_ENV !== "production" &&
      defaultOption !== undefined &&
      options.length > 0 &&
      !options.some((opt) => opt.value === defaultOption)
    ) {
      console.warn(
        `InputSingleSelect: defaultOption "${defaultOption}" is not in the option set.`
      );
    }
  }, [defaultOption, options]);

  const [inputValue, setInputValue] = useState(selectedLabel);
  useEffect(() => {
    if (!isOpen) setInputValue(selectedLabel);
  }, [selectedLabel, isOpen]);
  useEffect(() => {
    if (isOpen && options.some((opt) => opt.value === effectiveValue)) {
      setInputValue(selectedLabel);
    }
  }, [value]);

  // A committed free-form value (open mode, outside the set) appears in the
  // dropdown as a real, selected row — not as a create-row impostor — and
  // re-picking it routes through the toggle-off. It is its own group, so a
  // line separates it from the set.
  const items = useMemo<DropdownItem[]>(() => {
    const set = toDropdownItems(optionsProp);
    if (strict || !effectiveValue) return set;
    if (options.some((opt) => opt.value === effectiveValue)) return set;
    return [
      {
        kind: "group",
        items: [
          { kind: "option", value: effectiveValue, title: effectiveValue },
        ],
      },
      ...set,
    ];
  }, [optionsProp, strict, effectiveValue, options]);

  const filterText = typeIn ? inputValue : "";
  const hasSearchTerm = filterText.trim() !== "";

  const trimmedInput = filterText.trim().toLowerCase();
  const exactVisibleMatch =
    (!strict && effectiveValue.toLowerCase() === trimmedInput) ||
    options.some(
      (opt) =>
        opt.value.toLowerCase() === trimmedInput ||
        opt.title.toLowerCase() === trimmedInput
    );
  const showCreateOption = !strict && hasSearchTerm && !exactVisibleMatch;

  const { isValid, errorMessage } = useValidation({
    value: effectiveValue,
    options,
    strict,
    externalIsError,
    onValidationError,
  });

  const [invalidCommit, setInvalidCommit] = useState(false);

  function handleInputChange(e: React.ChangeEvent<HTMLInputElement>) {
    const newValue = e.target.value;
    setInputValue(newValue);
    setInvalidCommit(false);

    onChange?.(e);

    if (!isOpen) {
      setIsOpen(true);
    }

    setHighlightedIndex(0);
    setIsKeyboardNav(false);
  }

  function emitValue(next: string) {
    if (onChange) {
      const syntheticEvent = {
        target: { value: next },
        currentTarget: { value: next },
        type: "change",
        bubbles: true,
        cancelable: true,
      } as React.ChangeEvent<HTMLInputElement>;
      onChange(syntheticEvent);
    }
    onValueChange?.(next);
  }

  function commit(nextValue: string, nextLabel: string) {
    setInputValue(nextLabel);
    emitValue(nextValue);
    setIsOpen(false);
    focusTrigger();
  }

  function handleOptionSelect(option: DropdownOption) {
    if (option.disabled) return;

    if (option.value === value && value !== "") {
      if (defaultOption !== undefined) {
        setIsOpen(false);
        focusTrigger();
        return;
      }
      setInputValue("");
      emitValue("");
      setHighlightedIndex(-1);
      focusTrigger();
      return;
    }

    commit(option.value, option.title);
  }

  useEffect(() => {
    if (!isOpen) setInvalidCommit(false);
  }, [isOpen]);

  function toggleDropdown() {
    if (disabled) return;
    setIsOpen((prev) => {
      const newOpen = !prev;
      if (newOpen) {
        if (typeIn) setInputValue("");
        setHighlightedIndex(-1);
      }
      return newOpen;
    });
    focusTrigger();
  }

  return (
    <Dropdown.Anchor asChild>
      <div
        role="presentation"
        className="opal-input-single-select"
        data-trigger={trigger}
        // A button trigger is the whole field, padding included, so the
        // toggle lives on the root; the input inside carries the keyboard,
        // and the chevron and rightChildren stop propagation. The list is
        // portalled, so its clicks bubble here through React's tree too: a
        // foldable title, the search field or the padding must not toggle
        // the list. Only a pick closes it, and the rows do that themselves.
        //
        // A wrapping <label> forwards a click on anything but the input to
        // the input, which would reach here and toggle a second time: a click
        // on the field's padding would open and close at once. Cancelling the
        // click's default action drops the forwarded click; nothing else in
        // here relies on it, since focus moves on mousedown.
        onClick={
          typeIn
            ? undefined
            : (event) => {
                if (
                  event.target instanceof Node &&
                  floatingRef.current?.contains(event.target)
                ) {
                  return;
                }
                event.preventDefault();
                toggleDropdown();
              }
        }
      >
        <Dropdown.Trigger asChild typeIn={typeIn} behavior="none">
          <InputTypeIn
            name={name}
            placeholder={placeholder}
            aria-label={ariaLabel ?? placeholder}
            aria-invalid={!isValid}
            aria-describedby={!isValid ? `${fieldId}-error` : undefined}
            readOnly={!typeIn}
            open={isOpen}
            icon={
              typeIn
                ? searchIcon
                  ? "search"
                  : undefined
                : selectedOption?.icon
            }
            value={inputValue}
            onChange={handleInputChange}
            onClick={() => {
              if (!typeIn) return;
              if (!isOpen) {
                setInputValue(selectedLabel);
                setIsOpen(true);
                setHighlightedIndex(-1);
              }
            }}
            onKeyDown={(event) => {
              if (
                typeIn &&
                event.key === "Enter" &&
                strict &&
                isOpen &&
                highlightedIndex < 0 &&
                inputValue.trim() !== ""
              ) {
                event.preventDefault();
                event.stopPropagation();
                setInvalidCommit(true);
              }
            }}
            variant={
              disabled
                ? "disabled"
                : !isValid || invalidCommit
                  ? "error"
                  : undefined
            }
            rightChildren={
              <>
                {rightChildren && (
                  <div
                    role="presentation"
                    className="flex items-center"
                    onPointerDown={(e) => {
                      e.stopPropagation();
                    }}
                    onClick={(e) => {
                      e.stopPropagation();
                    }}
                  >
                    {rightChildren}
                  </div>
                )}
                <SelectChevron
                  isOpen={isOpen}
                  disabled={disabled}
                  onToggle={toggleDropdown}
                />
              </>
            }
            {...rest}
          />
        </Dropdown.Trigger>

        <Dropdown.Data
          items={items}
          label={ariaLabel ?? placeholder}
          query={typeIn ? inputValue : undefined}
          highlightExactQuery={typeIn}
          search={
            search
              ? {
                  placeholder: strings.selectSearchPlaceholder,
                  onChange: onSearchChange,
                }
              : undefined
          }
          value={effectiveValue}
          closeOnSelect={false}
          exactText={typeIn ? inputValue || effectiveValue : effectiveValue}
          onSelect={handleOptionSelect}
          create={
            showCreateOption
              ? {
                  text: filterText.trim(),
                  onCreate: (text) => commit(text, text),
                }
              : undefined
          }
          otherOptionsTitle={
            showOtherOptions
              ? (separatorLabel ?? strings.comboBoxOtherOptions)
              : undefined
          }
          maxHeight={dropdownMaxHeight}
          onReachEnd={onReachEnd}
        />

        {!isValid && errorMessage && externalIsError === undefined && (
          <FieldMessage variant="error" className="ms-0.5 mt-1">
            <FieldMessage.Content
              id={`${fieldId}-error`}
              role="alert"
              className="ms-0.5"
            >
              {errorMessage}
            </FieldMessage.Content>
          </FieldMessage>
        )}
      </div>
    </Dropdown.Anchor>
  );
}

export { SingleSelectField };
