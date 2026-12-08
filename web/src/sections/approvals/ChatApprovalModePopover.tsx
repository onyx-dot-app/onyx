"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import {
  LineItemButton,
  Popover,
  PopoverMenu,
  SelectButton,
} from "@opal/components";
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

interface ChatApprovalModePopoverProps {
  /** Null for a chat that does not exist yet. */
  chatSessionId: string | null;
  toolConfiguration: ToolConfigurationHandle;
  disabled: boolean;
}

/**
 * The composer's approvals button: how this chat decides the actions that
 * need approval. Auto and Default apply on the click; Custom opens the modal
 * that holds the chat's policy of each action.
 */
export default function ChatApprovalModePopover({
  chatSessionId,
  toolConfiguration,
  disabled,
}: ChatApprovalModePopoverProps) {
  const t = useTranslations("chat.input.approvalMode");
  const [open, setOpen] = useState(false);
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

  function pick(mode: ChatApprovalMode) {
    if (blocked(mode) !== undefined) return;
    setOpen(false);
    if (mode === "custom") setEditing(true);
    else setApprovalMode(mode);
  }

  return (
    <>
      <Popover open={open} onOpenChange={setOpen}>
        <Popover.Trigger asChild>
          <SelectButton
            disabled={disabled}
            variant="select-light"
            icon={MODE_ICONS[approvalMode]}
            state={approvalMode === "default" ? "empty" : "selected"}
            tooltip={t("tooltip", { mode: t(`modes.${approvalMode}.title`) })}
            aria-label={t("tooltip", {
              mode: t(`modes.${approvalMode}.title`),
            })}
            data-testid="approval-mode-toggle"
          />
        </Popover.Trigger>
        <Popover.Content side="bottom" align="start" width={60}>
          <PopoverMenu>
            {MODES.map((mode) => (
              <LineItemButton
                key={mode}
                icon={MODE_ICONS[mode]}
                title={t(`modes.${mode}.title`)}
                description={t(`modes.${mode}.description`)}
                state={mode === approvalMode ? "selected" : "empty"}
                disabled={blocked(mode) !== undefined}
                tooltip={blocked(mode)}
                onClick={() => pick(mode)}
              />
            ))}
          </PopoverMenu>
        </Popover.Content>
      </Popover>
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
