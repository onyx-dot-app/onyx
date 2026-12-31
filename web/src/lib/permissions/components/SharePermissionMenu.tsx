"use client";

import { useTranslations } from "next-intl";
import {
  Dropdown,
  RowAction,
  SelectButton,
  type DropdownItem,
  type DropdownRow,
  type DropdownWidth,
} from "@opal/components";
import { SvgMinusCircle } from "@opal/icons";
import type { IconFunctionComponent, RichNodes, RichStr } from "@opal/types";

export interface SharePermissionMenuOption<T extends string> {
  value: T;
  label: string;
  /** A shorter label for the trigger. */
  shortLabel?: string;
  icon?: IconFunctionComponent;
  /** What the permission allows, under its label in the list. */
  description?: string | RichStr | RichNodes;
  /** Why the option cannot be picked now: it is off, with this tooltip. */
  disabledReason?: string;
}

export interface SharePermissionMenuProps<T extends string> {
  value: T;
  options: SharePermissionMenuOption<T>[];
  onChange?: (value: T) => void;
  onRemove?: () => void;
  removeLabel?: string;
  disabled?: boolean;
  /** A fixed width for the open list. Left out, it follows the trigger. */
  menuWidth?: DropdownWidth;
  /** The trigger edge that the open list lines up with. */
  menuAlign?: "start" | "end";
  /** The status row's qualifier already shows the scope icon — the mock's
      scope pill is text + chevron only */
  showTriggerIcon?: boolean;
  ariaLabel?: string;
  /** `"row"` renders a full-width `RowAction` for a table cell: a
      chevron trigger when it can change, static text when it cannot. */
  layout?: "inline" | "row";
  /** A second titled choice in the same menu, such as a group's install
      setting, with its own selected value. */
  section?: SharePermissionMenuSection;
}

export interface SharePermissionMenuSection {
  title: string;
  value: string;
  options: {
    value: string;
    label: string;
    /** A shorter label for the trigger. */
    shortLabel?: string;
    description?: string | RichStr | RichNodes;
  }[];
  onChange: (value: string) => void;
}

const SECTION_PREFIX = "section:";

export default function SharePermissionMenu<T extends string>({
  value,
  options,
  onChange,
  onRemove,
  removeLabel,
  disabled = false,
  menuWidth,
  menuAlign,
  showTriggerIcon = true,
  ariaLabel,
  layout = "inline",
  section,
}: SharePermissionMenuProps<T>) {
  const t = useTranslations("chat.modals.share");
  const selectedOption =
    options.find((option) => option.value === value) ?? options[0];
  const label = ((option) => option?.shortLabel ?? option?.label)(
    selectedOption ??
      section?.options.find((option) => option.value === section.value)
  );

  if (label === undefined) {
    return null;
  }

  const triggerIcon = showTriggerIcon ? selectedOption?.icon : undefined;

  const readOnly = !onChange && !onRemove && !section;
  // An inline trigger that is off for a moment stays mounted, so it keeps focus.
  if (readOnly || (disabled && layout === "row")) {
    if (layout === "row") {
      return (
        <RowAction aria-label={ariaLabel} icon={triggerIcon}>
          {label}
        </RowAction>
      );
    }
    return (
      <SelectButton
        chevron
        aria-label={ariaLabel}
        disabled
        icon={triggerIcon}
        labelColor="text-04"
        labelFont="main-ui-action"
        size="sm"
        variant="select-light"
      >
        {label}
      </SelectButton>
    );
  }

  const items: DropdownItem[] = [
    // Options that cannot change stay out; the trigger still shows the value.
    ...(onChange ? options : []).map(
      (option): DropdownItem => ({
        kind: "option",
        value: option.value,
        icon: option.icon,
        title: option.label,
        description: option.description,
        disabled: !!option.disabledReason,
        tooltip: option.disabledReason,
      })
    ),
    ...(section
      ? [
          {
            kind: "group" as const,
            title: section.title,
            items: section.options.map(
              (option): DropdownRow => ({
                kind: "option",
                value: SECTION_PREFIX + option.value,
                title: option.label,
                description: option.description,
              })
            ),
          },
        ]
      : []),
    ...(onRemove
      ? [
          {
            kind: "group" as const,
            items: [
              {
                kind: "action" as const,
                id: "remove-access",
                icon: SvgMinusCircle,
                danger: true,
                title: removeLabel ?? t("permissionMenu.removeAccess.label"),
                onSelect: onRemove,
              },
            ],
          },
        ]
      : []),
  ];

  return (
    <Dropdown width={menuWidth} align={menuAlign} disabled={disabled}>
      <Dropdown.Trigger asChild>
        {layout === "row" ? (
          <RowAction chevron aria-label={ariaLabel} icon={triggerIcon}>
            {label}
          </RowAction>
        ) : (
          <SelectButton
            chevron
            aria-label={ariaLabel}
            disabled={disabled}
            icon={triggerIcon}
            labelColor="text-04"
            labelFont="main-ui-action"
            size="sm"
            variant="select-light"
          >
            {label}
          </SelectButton>
        )}
      </Dropdown.Trigger>
      <Dropdown.Data
        label={ariaLabel}
        values={
          new Set(section ? [value, SECTION_PREFIX + section.value] : [value])
        }
        closeOnSelect
        onSelect={(option) => {
          if (section && option.value.startsWith(SECTION_PREFIX)) {
            section.onChange(option.value.slice(SECTION_PREFIX.length));
            return;
          }
          const next = options.find((o) => o.value === option.value);
          if (next) onChange?.(next.value);
        }}
        items={items}
      />
    </Dropdown>
  );
}
