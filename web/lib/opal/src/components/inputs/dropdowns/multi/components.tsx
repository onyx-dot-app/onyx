"use client";

import { useCallback, useEffect, useId, useMemo, useRef } from "react";
import { useOpalStrings } from "@opal/strings";
import {
  TagField,
  type TagItem,
} from "@opal/components/inputs/texts/input-type-in-tag/TagField";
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
import type { MultiSelectFieldProps } from "../types";
import { useInputDisabled } from "@opal/components/inputs/disabled";

/**
 * MultiSelectField — the multi-arity implementation behind the family's two
 * public components. Internal to Opal; app code uses `InputMultiSelect`
 * (button trigger) or `InputMultiComboBox` (type-in trigger).
 *
 * `InputTypeInTag`'s chips-in-input chrome on `@opal/Dropdown`. Chosen
 * options render as Tags. With a `"type-in"` trigger typing filters the
 * option set; with a `"button"` trigger there is no text input and the
 * chips are the whole field. Free tagging with no set to pick from is
 * `InputTypeInTag` itself.
 *
 * The `TagField` renders its own input, out of `Dropdown.Trigger`'s reach,
 * so this engine wires the trigger through the dropdown's context.
 *
 * Inside `InputHorizontal` or `InputVertical`, the row's `disabled` and
 * `disabledTooltip` apply to it too. `TagField` shows `tooltip`.
 */
function MultiSelectField(props: MultiSelectFieldProps) {
  const autoId = useId();
  const fieldId = `multi-select-${autoId}`;
  const disabled = useInputDisabled(props.disabled);
  return (
    <Dropdown id={fieldId} disabled={disabled} tabKey="walk">
      <MultiSelectFieldInner {...props} disabled={disabled} />
    </Dropdown>
  );
}

function MultiSelectFieldInner(props: MultiSelectFieldProps) {
  const {
    tags,
    onRemoveTag,
    options: optionsProp,
    onSelectOption,
    placeholder,
    variant = "primary",
    disabled = false,
    tooltip,
    icon,
    onClear,
    minRows,
    maxRows,
    focusOnMount,
    dropdownMaxHeight,
    showTags = true,
  } = props;
  const strings = useOpalStrings();
  const typeIn = props.trigger !== "button";
  const search = props.trigger === "button" && (props.search ?? false);
  const value = props.value ?? "";
  const onChange = props.onChange;
  const onAdd = props.onAdd;
  const mode = props.mode ?? "closed";

  const {
    isOpen,
    setIsOpen,
    setHighlightedIndex,
    setIsKeyboardNav,
    setAnchorRef,
    setTriggerRef,
    focusTrigger,
    getTriggerProps,
  } = useDropdownContext();

  const inputRef = useRef<HTMLInputElement>(null);
  const triggerRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    setTriggerRef(typeIn ? inputRef.current : triggerRef.current);
  }, [typeIn, setTriggerRef]);

  const flatOptions = useMemo(() => flattenOptions(optionsProp), [optionsProp]);
  const freeEntry = typeIn && mode === "open";

  const selectedValues = useMemo(
    () => new Set(tags.map((tag) => tag.id)),
    [tags]
  );

  const iconTags = useMemo<TagItem[]>(() => {
    const iconByValue = new Map(
      flatOptions.map((option) => [option.value, option.icon])
    );
    return tags.map((tag) =>
      tag.icon ? tag : { ...tag, icon: iconByValue.get(tag.id) }
    );
  }, [tags, flatOptions]);

  const items = useMemo<DropdownItem[]>(() => {
    const set = toDropdownItems(optionsProp);
    if (!freeEntry) return set;
    const optionValues = new Set(flatOptions.map((option) => option.value));
    const custom = tags
      .filter((tag) => !optionValues.has(tag.id))
      .map<DropdownOption>((tag) => ({
        kind: "option",
        value: tag.id,
        title: tag.label,
      }));
    if (custom.length === 0) return set;
    return [{ kind: "group", items: custom }, ...set];
  }, [optionsProp, freeEntry, flatOptions, tags]);

  const hasInvalidTag = useMemo(() => {
    if (freeEntry) return false;
    const optionValues = new Set(flatOptions.map((option) => option.value));
    return tags.some((tag) => !tag.locked && !optionValues.has(tag.id));
  }, [freeEntry, flatOptions, tags]);

  const wasOpenRef = useRef(false);
  useEffect(() => {
    if (typeIn && wasOpenRef.current && !isOpen && value !== "") onChange?.("");
    wasOpenRef.current = isOpen;
  }, [typeIn, isOpen, value, onChange]);

  const filterText = typeIn ? value : "";
  const hasSearchTerm = filterText.trim() !== "";
  const trimmedValue = value.trim().toLowerCase();
  const exactOptionMatch =
    flatOptions.some(
      (option) =>
        option.value.toLowerCase() === trimmedValue ||
        option.title.toLowerCase() === trimmedValue
    ) ||
    tags.some(
      (tag) =>
        tag.id.toLowerCase() === trimmedValue ||
        tag.label.toLowerCase() === trimmedValue
    );
  const showCreateOption = freeEntry && hasSearchTerm && !exactOptionMatch;

  const handleOptionSelect = useCallback(
    (option: DropdownOption) => {
      if (option.disabled) return;
      const real = flatOptions.find((o) => o.value === option.value);
      if (real) {
        if (selectedValues.has(real.value)) {
          onRemoveTag(real.value);
        } else {
          onSelectOption(real);
        }
      } else if (selectedValues.has(option.value)) {
        onRemoveTag(option.value);
      }
      onChange?.("");
      focusTrigger();
    },
    [
      flatOptions,
      selectedValues,
      onRemoveTag,
      onSelectOption,
      onChange,
      focusTrigger,
    ]
  );

  const handleCreate = useCallback(
    (text: string) => {
      const trimmed = text.trim();
      if (trimmed) onAdd?.(trimmed);
      onChange?.("");
      focusTrigger();
    },
    [onAdd, onChange, focusTrigger]
  );

  const { onKeyDown, ...triggerAria } = getTriggerProps({ typeIn });

  return (
    <TagField
      tags={showTags ? iconTags : []}
      onRemoveTag={onRemoveTag}
      readOnly={!typeIn}
      triggerRef={triggerRef}
      value={value}
      onChange={(next) => {
        onChange?.(next);
        if (!isOpen) setIsOpen(true);
        // No filter, no implicit pick: Enter on an empty input must not
        // commit the first row.
        setHighlightedIndex(next.trim() === "" ? -1 : 0);
        setIsKeyboardNav(false);
      }}
      placeholder={placeholder}
      variant={hasInvalidTag ? "error" : variant}
      disabled={disabled}
      tooltip={tooltip}
      icon={icon}
      onClear={onClear}
      minRows={minRows}
      maxRows={maxRows}
      focusOnMount={focusOnMount}
      rootRef={setAnchorRef}
      open={isOpen}
      inputRef={inputRef}
      onInputKeyDown={onKeyDown}
      onInputClick={() => setIsOpen((prev) => (typeIn ? true : !prev))}
      inputAriaProps={{
        ...triggerAria,
        "aria-label": placeholder ?? "",
        "aria-invalid": hasInvalidTag,
      }}
    >
      <SelectChevron
        isOpen={isOpen}
        disabled={disabled}
        onToggle={() => {
          setIsOpen((prev) => !prev);
          focusTrigger();
        }}
      />

      <Dropdown.Data
        items={items}
        label={placeholder ?? ""}
        query={typeIn ? value : undefined}
        search={
          search ? { placeholder: strings.selectSearchPlaceholder } : undefined
        }
        values={selectedValues}
        closeOnSelect={false}
        onSelect={handleOptionSelect}
        create={
          showCreateOption
            ? { text: value.trim(), onCreate: handleCreate }
            : undefined
        }
        maxHeight={dropdownMaxHeight}
      />
    </TagField>
  );
}

export { MultiSelectField, type TagItem };
