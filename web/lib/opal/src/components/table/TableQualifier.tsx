"use client";

import React, { useId } from "react";
import { cn } from "@opal/utils";
import { useTableSize } from "@opal/components/table/TableSizeContext";
import type { IconFunctionComponent } from "@opal/types";
import type { QualifierContentType } from "@opal/components/table/types";
import { InputCheckbox, Tooltip } from "@opal/components";
import { useOpalStrings } from "@opal/strings";

interface TableQualifierProps {
  /** Content type displayed in the qualifier */
  content: QualifierContentType;
  /** Why the row cannot be selected. Given, the checkbox is disabled but
   * focusable, and the qualifier shows the reason on hover and focus. */
  disabledReason?: string;
  /** Whether to show a selection control overlay */
  selectable?: boolean;
  /** `"radio"` picks one row of the table; `"checkbox"` toggles each row. */
  selectMode?: "checkbox" | "radio";
  /** The name that groups the radios of one table. */
  radioName?: string;
  /** Whether the row is currently selected */
  selected?: boolean;
  /** Called when the control is toggled */
  onSelectChange?: (selected: boolean) => void;
  /** The selection checkbox label. @default "Select row" */
  selectLabel?: string;
  /** Icon component to render (for "icon" content). */
  icon?: IconFunctionComponent;
  /** Image source URL (for "image" content). */
  imageSrc?: string;
  /** Image alt text (for "image" content). */
  imageAlt?: string;
  /** Show a tinted background container behind the content. */
  background?: boolean;
  /** The icon is an avatar: 28px or 24px by row height, instead of 16px. */
  avatar?: boolean;
}

// An icon is Opal's standard 16px at every row height; an avatar fills more
// of the tile, by row height.
const AVATAR_SIZES = { 2.75: 28, 2.25: 24 } as const;
const ICON_SIZE = 16;

function getOverlayStyles(selected: boolean, disabled: boolean) {
  // A disabled checkbox shows over the icon only while it has focus.
  if (disabled) {
    return selected
      ? "flex bg-action-selection-00"
      : "flex opacity-0 focus-within:opacity-100 bg-background-tint-01";
  }
  if (selected) {
    return "flex bg-action-selection-00";
  }
  return "flex opacity-0 group-hover/row:opacity-100 group-focus-within/row:opacity-100 bg-background-tint-01";
}

function TableQualifier({
  content,
  disabledReason,
  selectable = false,
  selectMode = "checkbox",
  radioName,
  selected = false,
  onSelectChange,
  selectLabel,
  icon: Icon,
  imageSrc,
  imageAlt = "",
  background = false,
  avatar = false,
}: TableQualifierProps) {
  const resolvedSize = useTableSize();
  const strings = useOpalStrings();
  const reasonId = useId();
  const disabled = disabledReason !== undefined;
  const iconSize = avatar ? AVATAR_SIZES[resolvedSize] : ICON_SIZE;
  const overlayStyles = getOverlayStyles(selected, disabled);

  function renderContent() {
    switch (content) {
      case "icon":
        // shrink-0 and overflow-visible: a flex item may otherwise shrink the
        // SVG, and its own default overflow cuts a stroke at its edge. The
        // stroke is currentColor, so text-02 colors it.
        return Icon ? (
          <Icon
            size={iconSize}
            className="shrink-0 overflow-visible text-text-02"
          />
        ) : null;

      case "image":
        return imageSrc ? (
          <img
            src={imageSrc}
            alt={imageAlt}
            className="h-full w-full rounded-08 object-cover"
          />
        ) : null;

      case "checkbox":
      default:
        return null;
    }
  }

  const inner = renderContent();
  const showBackground = background && content !== "checkbox";

  const qualifier = (
    <div
      className={cn(
        "group relative inline-flex shrink-0 items-center justify-center",
        resolvedSize === 2.75 ? "h-9 w-9" : "h-7 w-7",
        disabled ? "cursor-not-allowed" : "cursor-default"
      )}
    >
      {showBackground ? (
        <div
          className={cn(
            "tbl-qualifier-tile flex items-center justify-center rounded-08 transition-colors",
            // Only an image needs the tile's corners clipped.
            content === "image" && "overflow-hidden",
            resolvedSize === 2.75 ? "h-9 w-9" : "h-7 w-7",
            disabled
              ? "bg-background-neutral-03"
              : selected && "bg-action-selection-00"
          )}
          // At rest the tile's colour depends on the row's (see styles.css).
          data-rest={!disabled && !selected ? "" : undefined}
        >
          {inner}
        </div>
      ) : (
        inner
      )}

      {selectable && (
        <div
          className={cn(
            "absolute inset-0 items-center justify-center rounded-08",
            content === "checkbox" ? "flex" : overlayStyles
          )}
        >
          {selectMode === "radio" ? (
            // A native radio: the radios of one table form a group, and the
            // arrow keys move the pick. aria-disabled, not disabled, keeps a
            // row that cannot be picked in reach, so focus reads its reason.
            <input
              type="radio"
              name={radioName}
              className="tbl-radio"
              aria-label={selectLabel ?? strings.selectRow}
              aria-describedby={disabled ? reasonId : undefined}
              aria-disabled={disabled || undefined}
              data-disabled={disabled || undefined}
              checked={selected}
              onChange={() => {
                if (!disabled) onSelectChange?.(true);
              }}
            />
          ) : (
            <InputCheckbox
              aria-label={selectLabel ?? strings.selectRow}
              aria-describedby={disabled ? reasonId : undefined}
              checked={selected}
              onCheckedChange={onSelectChange}
              disabled={disabled}
              focusableWhenDisabled
            />
          )}
          {/* Hidden, so it is read only as the control's description. */}
          {disabled && (
            <span id={reasonId} hidden>
              {disabledReason}
            </span>
          )}
        </div>
      )}
    </div>
  );

  if (!selectable) return qualifier;

  // Over an icon or image the disabled checkbox shows only on focus, so the
  // whole qualifier carries the reason, on hover and on focus. The tooltip
  // stays mounted while the reason comes and goes, so the checkbox keeps focus.
  return (
    <Tooltip tooltip={disabledReason ?? ""} suppressed={!disabled}>
      {qualifier}
    </Tooltip>
  );
}

export default TableQualifier;
