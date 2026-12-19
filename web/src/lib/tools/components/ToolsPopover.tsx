"use client";

import { useState, useCallback, useEffect } from "react";
import { useTranslations } from "next-intl";
import {
  Button,
  Dropdown,
  LineItemButton,
  type DropdownMenuItem,
  type DropdownView,
} from "@opal/components";
import {
  SvgActions,
  SvgChevronRight,
  SvgLink,
  SvgPlug,
  SvgUnplug,
} from "@opal/icons";
import { Section } from "@opal/layouts";
import type { MinimalAgent } from "@/lib/agents/types";
import useCCPairs from "@/hooks/useCCPairs";
import { getSourceMetadata } from "@/lib/connectors/utils";
import { hasPermission } from "@/lib/permissions/utils";
import { useProjectsContext } from "@/lib/projects/providers";
import { useSettings } from "@/lib/settings/hooks";
import { FILE_READER_TOOL_ID, SEARCH_TOOL_ID } from "@/lib/tools/constants";
import type { ToolConfigurationHandle } from "@/lib/tools/hooks";
import { ToolsPopoverProvider, useToolsPopover } from "@/lib/tools/providers";
import { SOURCES_VIEW, useToolRows } from "@/lib/tools/components/ToolLineItem";
import { Permission } from "@/lib/types";
import { useUser } from "@/providers/UserProvider";
import ChromeSwitchLineItem, {
  useChromeSwitchAvailable,
  type ChromeSwitchHandle,
} from "@/sections/chat/browser/ChromeSwitchLineItem";
import {
  useAgentChatIntegrations,
  useChatIntegrationsView,
} from "@/lib/integrations/hooks";
import type { MemberIntegration } from "@/lib/integrations/types";

export interface ToolsPopoverProps {
  agent: MinimalAgent;
  toolConfiguration: ToolConfigurationHandle;
  disabled?: boolean;
  /** Mentions a connected integration in the message. */
  onPickIntegration: (integration: MemberIntegration) => void;
}

/**
 * The Actions menu of the chat input bar: the agent's tools, the "Your
 * Chrome" switch and the integrations. The sources of Search and the
 * integrations are views of the same dropdown: each one takes the place of
 * the first list, and its Back row returns.
 */
export default function ToolsPopover({
  agent,
  toolConfiguration,
  disabled = false,
  onPickIntegration,
}: ToolsPopoverProps) {
  const [open, setOpen] = useState(false);
  const close = useCallback(() => setOpen(false), []);

  useEffect(() => {
    setOpen(false);
  }, [agent.id]);

  return (
    <ToolsPopoverProvider
      agent={agent}
      toolConfiguration={toolConfiguration}
      close={close}
    >
      <ToolsDropdown
        open={open}
        onOpenChange={setOpen}
        disabled={disabled}
        onPickIntegration={onPickIntegration}
      />
    </ToolsPopoverProvider>
  );
}

/** The key of the integrations view in the dropdown's `views`. */
const INTEGRATIONS_VIEW = "integrations";

/** The sources view: one switch per source that the agent can search. */
function useSourcesView(): DropdownView {
  const t = useTranslations("actions");
  const tCommon = useTranslations("common");
  const {
    configuredSources,
    isSourceEnabled,
    toggleSource,
    enableAllSources,
    disableAllSources,
  } = useToolsPopover();
  const allDisabled = configuredSources.every(
    (source) => !isSourceEnabled(source.uniqueKey)
  );

  return {
    key: SOURCES_VIEW,
    search: {
      placeholder: t("toolsPopover.sourceFilters.searchPlaceholder"),
      back: tCommon("backButton.label"),
    },
    maxHeight: "20rem",
    items: [
      {
        kind: "action",
        id: "all-sources",
        title: allDisabled
          ? t("toolsPopover.enableAllSources.label")
          : t("toolsPopover.disableAllSources.label"),
        icon: allDisabled ? SvgPlug : SvgUnplug,
        pinned: true,
        keepOpen: true,
        onSelect: allDisabled ? enableAllSources : disableAllSources,
      },
      {
        kind: "group",
        items: configuredSources.map((source) => ({
          kind: "toggle",
          id: `source-${source.uniqueKey}`,
          title: source.displayName,
          icon: getSourceMetadata(source.internalName).icon,
          checked: isSourceEnabled(source.uniqueKey),
          onCheckedChange: () => toggleSource(source.uniqueKey),
        })),
      },
    ],
  };
}

interface ToolsDropdownProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  disabled: boolean;
  onPickIntegration: (integration: MemberIntegration) => void;
}

function ToolsDropdown({
  open,
  onOpenChange,
  disabled,
  onPickIntegration,
}: ToolsDropdownProps) {
  const t = useTranslations("actions");
  const tIntegrations = useTranslations("plugins.chat.popover");
  const tChrome = useTranslations("chat.chromeBrowser.switch");
  const { agent, toolConfiguration } = useToolsPopover();
  const catalog = useAgentChatIntegrations(agent.id);
  const { permissions } = useUser();
  const { vectorDbEnabled } = useSettings();
  const { ccPairs } = useCCPairs(vectorDbEnabled);
  const { currentProjectId, allCurrentProjectFiles } = useProjectsContext();
  const chromeAvailable = useChromeSwitchAvailable();
  // State, not a ref: the row's markup is built in a function of the list.
  const [chromeSwitch, setChromeSwitch] = useState<ChromeSwitchHandle | null>(
    null
  );
  // A view change shows two cards for a moment, each with a Your Chrome row.
  // The row of the card that leaves must not clear the handle of the other,
  // so only a handle is kept. Stable: React attaches a ref again when the
  // callback changes, and each attach here sets state.
  const attachChromeSwitch = useCallback(
    (handle: ChromeSwitchHandle | null) => {
      if (handle) setChromeSwitch(handle);
    },
    []
  );

  const canManageConnectors = hasPermission(
    permissions,
    Permission.MANAGE_CONNECTORS
  );

  const displayTools = agent.tools.filter((tool) => {
    if (!tool.in_code_tool_id || tool.mcp_server_id) return false;
    if (!tool.chat_selectable) return false;
    if (tool.in_code_tool_id === FILE_READER_TOOL_ID) return false;
    if (tool.in_code_tool_id !== SEARCH_TOOL_ID) return true;
    // In a project, Search reads the project's files.
    if (currentProjectId) return Boolean(allCurrentProjectFiles?.length);
    // With no connectors, only a user who can add one sees Search.
    return canManageConnectors || ccPairs.length > 0;
  });

  const toolRows = useToolRows(displayTools);
  const sourcesView = useSourcesView();
  const integrationsView = useChatIntegrationsView({
    agentId: agent.id,
    toolConfiguration,
    catalog,
    disabled,
    onPick: onPickIntegration,
  });

  const items: DropdownMenuItem[] = [...toolRows];
  if (chromeAvailable) {
    items.push({
      kind: "custom",
      id: "chrome",
      keywords: [tChrome("title")],
      keepOpen: true,
      onActivate: () => chromeSwitch?.toggle(),
      render: (row) => (
        <ChromeSwitchLineItem ref={attachChromeSwitch} row={row} />
      ),
    });
  }
  items.push({
    kind: "custom",
    id: "integrations",
    keywords: [tIntegrations("trigger.label")],
    disabled,
    onActivate: (views) => views.push(INTEGRATIONS_VIEW),
    onSecondary: (views) => views.push(INTEGRATIONS_VIEW),
    render: ({ highlighted, props }) => (
      <LineItemButton
        presentational
        font="main-ui-action"
        interaction={highlighted ? "hover" : "rest"}
        disabled={disabled}
        icon={SvgLink}
        title={tIntegrations("trigger.label")}
        rounding={2}
        rightChildren={
          <Section
            width={1.5}
            height={1.5}
            justifyContent="center"
            alignItems="center"
          >
            <SvgChevronRight size={16} />
          </Section>
        }
        {...props}
      />
    ),
  });

  return (
    <Dropdown
      open={open}
      onOpenChange={onOpenChange}
      disabled={disabled}
      width={60}
    >
      <Dropdown.Trigger asChild>
        <Button
          data-testid="action-management-toggle"
          disabled={disabled}
          icon={SvgActions}
          interaction={open ? "hover" : "rest"}
          prominence="tertiary"
          tooltip={t("toolsPopover.manageActions.tooltip")}
          aria-label={t("toolsPopover.manageActions.tooltip")}
        />
      </Dropdown.Trigger>
      <Dropdown.Data
        label={t("toolsPopover.manageActions.tooltip")}
        search={{ placeholder: t("toolsPopover.search.placeholder") }}
        maxHeight="none"
        items={items}
        views={{
          [SOURCES_VIEW]: sourcesView,
          [INTEGRATIONS_VIEW]: integrationsView,
        }}
      />
    </Dropdown>
  );
}
