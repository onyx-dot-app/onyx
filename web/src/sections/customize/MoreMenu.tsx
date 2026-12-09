"use client";

import {
  Button,
  Dropdown,
  type DropdownMenuItem,
  type DropdownWidth,
} from "@opal/components";
import { SvgMoreHorizontal } from "@opal/icons";

interface MoreMenuProps {
  /** The button's accessible name, tooltip and the menu's label. */
  label: string;
  items: DropdownMenuItem[];
  /** In a page header the button has the header's default size. */
  header?: boolean;
  disabled?: boolean;
  /** The open list's width. @default 40 */
  width?: DropdownWidth;
  onMenuOpenChange?: (open: boolean) => void;
}

/** The "…" menu of a row, a card or a page header. */
export default function MoreMenu({
  label,
  items,
  header = false,
  disabled,
  width = 40,
  onMenuOpenChange,
}: MoreMenuProps) {
  return (
    <Dropdown
      align="end"
      width={width}
      disabled={disabled}
      onOpenChange={onMenuOpenChange}
    >
      <Dropdown.Trigger asChild>
        <Button
          size={header ? undefined : "sm"}
          prominence="tertiary"
          icon={SvgMoreHorizontal}
          aria-label={label}
          tooltip={label}
          disabled={disabled}
        />
      </Dropdown.Trigger>
      <Dropdown.Data label={label} items={items} />
    </Dropdown>
  );
}
