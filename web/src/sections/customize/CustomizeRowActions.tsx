"use client";

import { Button, Text, type DropdownMenuItem } from "@opal/components";
import { Section } from "@opal/layouts";
import type { RichStr } from "@opal/types";
import MoreMenu from "@/sections/customize/MoreMenu";

interface CustomizeRowActionsProps {
  /** Shown in place of the date while the item is off. */
  turnOn?: { label: string | RichStr; disabled: boolean; onClick: () => void };
  date?: string | null;
  menuLabel: string;
  menu: DropdownMenuItem[];
  onMenuOpenChange?: (open: boolean) => void;
}

/** The end of an Agents or Scheduled tasks row: Turn on, or the date, and
 * the "…" menu. */
export default function CustomizeRowActions({
  turnOn,
  date,
  menuLabel,
  menu,
  onMenuOpenChange,
}: CustomizeRowActionsProps) {
  return (
    <Section
      flexDirection="row"
      justifyContent="end"
      alignItems="center"
      width="auto"
      height="auto"
      gap={1}
      onClick={(event) => event.stopPropagation()}
    >
      {turnOn ? (
        <Button
          size="sm"
          prominence="secondary"
          disabled={turnOn.disabled}
          onClick={turnOn.onClick}
        >
          {turnOn.label}
        </Button>
      ) : (
        date && (
          <Text font="secondary-body" color="text-03" maxLines={1}>
            {date}
          </Text>
        )
      )}
      {menu.length > 0 ? (
        <MoreMenu
          label={menuLabel}
          items={menu}
          onMenuOpenChange={onMenuOpenChange}
        />
      ) : (
        <Section width={1.5} height="auto" />
      )}
    </Section>
  );
}
