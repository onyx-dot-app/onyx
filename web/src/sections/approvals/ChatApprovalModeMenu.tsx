"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { Dropdown, RowAction, type DropdownItem } from "@opal/components";
import { SvgSettings, SvgShield, SvgSparkle } from "@opal/icons";
import type { IconFunctionComponent } from "@opal/types";
import { useLanguageModels } from "@/lib/languageModels/hooks";
import type { ToolConfigurationHandle } from "@/lib/tools/hooks";
import type { ChatApprovalMode } from "@/lib/tools/types";
import ChatActionPoliciesModal from "@/sections/approvals/ChatActionPoliciesModal";

const MODE_ICONS = {
  auto: SvgSparkle,
  default: SvgShield,
  custom: SvgSettings,
} satisfies Record<ChatApprovalMode, IconFunctionComponent>;
const MODES: readonly ChatApprovalMode[] = ["auto", "default", "custom"];

interface ChatApprovalModeMenuProps {
  /** Null for a chat that does not exist yet. */
  chatSessionId: string | null;
  toolConfiguration: ToolConfigurationHandle;
  disabled: boolean;
}

/**
 * The composer's approvals menu: how this chat decides the actions that need
 * approval. Auto and Default apply on the click; Custom opens the modal that
 * holds the chat's policy of each action.
 */
export default function ChatApprovalModeMenu({
  chatSessionId,
  toolConfiguration,
  disabled,
}: ChatApprovalModeMenuProps) {
  const t = useTranslations("chat.input.approvalMode");
  const [editing, setEditing] = useState(false);
  const { defaultAutoApproval, isLoading } = useLanguageModels();
  const { approvalMode, setApprovalMode } = toolConfiguration;

  // The reason a mode cannot be picked now.
  function blocked(mode: ChatApprovalMode): string | undefined {
    if (mode === "auto" && defaultAutoApproval === null && !isLoading)
      return t("modes.auto.noModel");
    if (mode === "custom" && chatSessionId === null)
      return t("modes.custom.noChat");
    return undefined;
  }

  const items: DropdownItem[] = MODES.map((mode) => ({
    kind: "option",
    value: mode,
    icon: MODE_ICONS[mode],
    title: t(`modes.${mode}.title`),
    description: t(`modes.${mode}.description`),
    disabled: blocked(mode) !== undefined,
    tooltip: blocked(mode),
  }));
  const label = t("tooltip", { mode: t(`modes.${approvalMode}.title`) });

  return (
    <>
      <Dropdown align="end">
        <Dropdown.Trigger asChild>
          <RowAction
            chevron
            width="fit"
            disabled={disabled}
            icon={MODE_ICONS[approvalMode]}
            tooltip={label}
            aria-label={label}
            data-testid="approval-mode-toggle"
          >
            {t(`modes.${approvalMode}.title`)}
          </RowAction>
        </Dropdown.Trigger>
        <Dropdown.Data
          label={label}
          values={new Set([approvalMode])}
          closeOnSelect
          onSelect={(option) => {
            const mode = MODES.find((candidate) => candidate === option.value);
            if (mode === undefined) return;
            if (mode === "custom") setEditing(true);
            else setApprovalMode(mode);
          }}
          items={items}
        />
      </Dropdown>
      {editing && chatSessionId !== null && (
        <ChatActionPoliciesModal
          chatSessionId={chatSessionId}
          picks={toolConfiguration.actionPolicies ?? []}
          onClose={() => setEditing(false)}
          onSave={(picks) => {
            setApprovalMode("custom", picks);
            setEditing(false);
          }}
        />
      )}
    </>
  );
}
