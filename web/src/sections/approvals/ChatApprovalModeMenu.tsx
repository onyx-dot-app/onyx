"use client";

import { useTranslations } from "next-intl";
import {
  Dropdown,
  SelectButton,
  type DropdownItem,
  useCreateModal,
} from "@opal/components";
import { SvgCheckCircle, SvgSettings, SvgSparkle } from "@opal/icons";
import type { IconFunctionComponent } from "@opal/types";
import { useLanguageModels } from "@/lib/languageModels/hooks";
import type { ToolConfigurationHandle } from "@/lib/tools/hooks";
import type { ChatApprovalMode } from "@/lib/tools/types";
import ChatActionPoliciesModal from "@/sections/approvals/ChatActionPoliciesModal";

const MODE_ICONS = {
  auto: SvgSparkle,
  default: SvgCheckCircle,
  manual: SvgSettings,
} satisfies Record<ChatApprovalMode, IconFunctionComponent>;
const MODES: readonly ChatApprovalMode[] = ["default", "auto", "manual"];

interface ChatApprovalModeMenuProps {
  /** Null for a chat that does not exist yet. */
  chatSessionId: string | null;
  /** The agent of the chat. */
  agentId: number;
  toolConfiguration: ToolConfigurationHandle;
  disabled: boolean;
}

/**
 * The composer's approvals menu: how this chat decides the actions that need
 * approval. Auto and Default apply on the click; Manual opens the modal that
 * holds the chat's policy of each action.
 */
export default function ChatApprovalModeMenu({
  chatSessionId,
  agentId,
  toolConfiguration,
  disabled,
}: ChatApprovalModeMenuProps) {
  const t = useTranslations("chat.input.approvalMode");
  const editModal = useCreateModal();
  const { defaultAutoApproval, isLoading } = useLanguageModels();
  const { approvalMode, setApprovalMode } = toolConfiguration;

  // The reason a mode cannot be picked now.
  function blocked(mode: ChatApprovalMode): string | undefined {
    if (mode === "auto" && defaultAutoApproval === null && !isLoading)
      return t("modes.auto.noModel");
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
          <SelectButton
            variant="select-light"
            disabled={disabled}
            icon={MODE_ICONS[approvalMode]}
            state={approvalMode === "default" ? "empty" : "selected"}
            foldable={approvalMode === "default"}
            aria-label={label}
            data-testid="approval-mode-toggle"
          >
            {t(`modes.${approvalMode}.title`)}
          </SelectButton>
        </Dropdown.Trigger>
        <Dropdown.Data
          label={label}
          values={new Set([approvalMode])}
          closeOnSelect
          onSelect={(option) => {
            const mode = MODES.find((candidate) => candidate === option.value);
            if (mode === undefined) return;
            if (mode === "manual") editModal.toggle(true);
            else setApprovalMode(mode);
          }}
          items={items}
        />
      </Dropdown>
      <editModal.Provider>
        <ChatActionPoliciesModal
          chatSessionId={chatSessionId}
          agentId={agentId}
          picks={toolConfiguration.actionPolicies ?? []}
          onSave={(picks) => {
            setApprovalMode("manual", picks);
            editModal.toggle(false);
          }}
        />
      </editModal.Provider>
    </>
  );
}
