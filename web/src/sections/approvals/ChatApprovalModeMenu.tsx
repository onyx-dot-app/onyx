"use client";

import { useTranslations } from "next-intl";
import { Dropdown, SelectButton, type DropdownItem } from "@opal/components";
import { SvgCheckCircle, SvgSparkle } from "@opal/icons";
import type { IconFunctionComponent, RichStr } from "@opal/types";
import { markdown } from "@opal/utils";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { Permission } from "@/lib/types";
import { useLanguageModels } from "@/lib/languageModels/hooks";
import type { ToolConfigurationHandle } from "@/lib/tools/hooks";
import type { ChatApprovalMode } from "@/lib/tools/types";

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
 * The composer's approvals menu: how this chat decides the actions that need
 * approval. A mode applies on the click.
 */
export default function ChatApprovalModeMenu({
  toolConfiguration,
  disabled,
}: ChatApprovalModeMenuProps) {
  const t = useTranslations("chat.input.approvalMode");
  const { defaultAutoApproval, isLoading } = useLanguageModels();
  const { approvalMode, setApprovalMode } = toolConfiguration;

  const canSetModel = usePermissionAuthority(
    Permission.MANAGE_LLMS
  ).isGlobalHolder;

  // The reason a mode cannot be picked now. Who can set the model gets a
  // link to its page.
  function blocked(mode: ChatApprovalMode): string | RichStr | undefined {
    if (mode !== "auto" || defaultAutoApproval !== null || isLoading)
      return undefined;
    return canSetModel
      ? markdown(
          t("modes.auto.noModelLink", { url: ADMIN_ROUTES.LLM_MODELS.path })
        )
      : t("modes.auto.noModel");
  }

  const items: DropdownItem[] = MODES.map((mode) => ({
    kind: "option",
    value: mode,
    icon: MODE_ICONS[mode],
    title: t(`modes.${mode}.title`),
    description: t(`modes.${mode}.description`),
    disabled: blocked(mode) !== undefined,
    tooltip: blocked(mode),
    tooltipAlign: "follow",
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
            setApprovalMode(mode);
          }}
          items={items}
        />
      </Dropdown>
    </>
  );
}
