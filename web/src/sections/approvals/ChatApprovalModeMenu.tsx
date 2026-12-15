"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { Button, Dropdown, type DropdownItem } from "@opal/components";
import { SvgCheckCircle, SvgSparkle } from "@opal/icons";
import type { IconFunctionComponent } from "@opal/types";
import { useLanguageModels } from "@/lib/languageModels/hooks";
import type { ToolConfigurationHandle } from "@/lib/tools/hooks";
import type { ChatApprovalMode } from "@/lib/tools/types";
import { useHeldValue } from "@opal/hooks";

const MODE_ICONS = {
  auto: SvgSparkle,
  default: SvgCheckCircle,
} satisfies Record<ChatApprovalMode, IconFunctionComponent>;
const MODES: readonly ChatApprovalMode[] = ["default", "auto"];

interface ChatApprovalModeMenuProps {
  toolConfiguration: ToolConfigurationHandle;
  disabled: boolean;
}

/**
 * The composer's approvals menu: how this chat decides the actions that ask.
 * Manual asks the user each time; Auto lets the Auto Approval Model approve
 * safe calls first. Its trigger is a text button with the mode's name, Auto
 * in blue. With no Auto Approval Model, there is no choice, so the
 * menu does not show. A mode applies on the click.
 */
export default function ChatApprovalModeMenu({
  toolConfiguration,
  disabled,
}: ChatApprovalModeMenuProps) {
  const t = useTranslations("chat.input.approvalMode");
  const { defaultAutoApproval } = useLanguageModels();
  const { setApprovalMode } = toolConfiguration;
  // Until an uncached chat's options load, its mode reads as the default:
  // keep the last mode through the gap so the button does not flash.
  const approvalMode = useHeldValue(
    toolConfiguration.approvalMode,
    !toolConfiguration.optionsLoaded
  );
  const [open, setOpen] = useState(false);

  if (!defaultAutoApproval) return null;

  const items: DropdownItem[] = MODES.map((mode) => ({
    kind: "option",
    value: mode,
    icon: MODE_ICONS[mode],
    title: t(`modes.${mode}.title`),
    description: t(`modes.${mode}.description`),
  }));
  const label = t("tooltip", { mode: t(`modes.${approvalMode}.title`) });

  return (
    <>
      <Dropdown align="end" open={open} onOpenChange={setOpen}>
        <Dropdown.Trigger asChild>
          {/* A text button with the mode's name: Auto in blue. It keeps its
              hover look while the menu is open. */}
          <Button
            prominence="tertiary"
            variant={approvalMode === "auto" ? "action" : "default"}
            interaction={open ? "hover" : "rest"}
            disabled={disabled}
            aria-label={label}
            data-testid="approval-mode-toggle"
          >
            {t(`modes.${approvalMode}.title`)}
          </Button>
        </Dropdown.Trigger>
        <Dropdown.Data
          label={label}
          values={new Set([approvalMode])}
          closeOnSelect
          onSelect={(option) => {
            const mode = MODES.find((candidate) => candidate === option.value);
            if (mode === undefined) return;
            setApprovalMode(mode);
          }}
          items={items}
        />
      </Dropdown>
    </>
  );
}
