"use client";

import { escapeMarkdown, markdown } from "@opal/utils";
import { useNavigation } from "@opal/navigation";
import { Section } from "@opal/layouts";
import { Fragment, useMemo } from "react";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { useTranslations } from "next-intl";
import type { Route } from "next";
import {
  Button,
  LineItemButton,
  useDropdownViews,
  type DropdownMenuRow,
  type DropdownViews,
  type DropdownRowState,
} from "@opal/components";
import { Hoverable } from "@opal/core";
import { SvgChevronRight, SvgSettings, SvgSlash } from "@opal/icons";
import { getIconForAction } from "@/app/app/services/actionUtils";
import useCCPairs from "@/hooks/useCCPairs";
import { hasPermission } from "@/lib/permissions/utils";
import { useProjectsContext } from "@/lib/projects/providers";
import { useSettings } from "@/lib/settings/hooks";
import {
  IMAGE_GENERATION_TOOL_ID,
  SEARCH_TOOL_ID,
  WEB_SEARCH_TOOL_ID,
} from "@/lib/tools/constants";
import { useAvailableTools, useBuiltInToolNames } from "@/lib/tools/hooks";
import { useToolsPopover } from "@/lib/tools/providers";
import { ToolSnapshot } from "@/lib/tools/types";
import { getAdminConfigureInfo, getToolTooltip } from "@/lib/tools/utils";
import { noProp } from "@/lib/utils";
import { Permission } from "@/lib/types";
import EnabledCount from "@/lib/tools/components/EnabledCount";
import { useUser } from "@/providers/UserProvider";

const HOVER_GROUP = "ToolLineItem";

/** The key of the sources view in the tools dropdown's `views`. */
export const SOURCES_VIEW = "sources";

/** A button the row can offer on its right. At most one of each renders. */
type ToolAction =
  | { kind: "toggle"; count: { enabled: number; total: number } | null }
  | { kind: "configure"; href: string; tooltip: string }
  | { kind: "selectSources" };

/**
 * What a tool's row is, for the row's markup and for its entry in the
 * dropdown. One hook gives both, so they cannot disagree.
 */
function useToolRowState() {
  const t = useTranslations("actions");
  const { toolConfiguration, sourceCounts, togglePreferred, toggleEnabled } =
    useToolsPopover();
  const { permissions } = useUser();
  const { vectorDbEnabled } = useSettings();
  const { tools: availableTools } = useAvailableTools();
  const builtInToolNames = useBuiltInToolNames();
  const { ccPairs } = useCCPairs(vectorDbEnabled);
  const { currentProjectId } = useProjectsContext();

  const configureTooltips = useMemo(
    () => ({
      [IMAGE_GENERATION_TOOL_ID]: t(
        "toolsPopover.configureLinks.imageGeneration.tooltip"
      ),
      [WEB_SEARCH_TOOL_ID]: t("toolsPopover.configureLinks.webSearch.tooltip"),
      openapi: t("toolsPopover.configureLinks.openapi.tooltip"),
    }),
    [t]
  );
  const canManageActions = hasPermission(
    permissions,
    Permission.MANAGE_ACTIONS
  );
  const inProject = currentProjectId != null;

  return (tool: ToolSnapshot) => {
    const isPreferred = toolConfiguration.preferredToolId === tool.id;
    // Switched off for this chat. The row stays interactive: pressing it
    // turns the tool back on and pins it in one gesture.
    const isDisabled = toolConfiguration.disabledToolIds.includes(tool.id);

    const isSearchTool = tool.in_code_tool_id === SEARCH_TOOL_ID;
    // Inside a project the row searches that project's files, so it neither
    // owns the connector sources nor offers a way into them.
    const ownsSources = isSearchTool && !inProject;
    const needsConnectors = ownsSources && ccPairs.length === 0;
    const hasSourcesView = ownsSources && !needsConnectors;

    const isConfigured = availableTools.some(({ id }) => id === tool.id);
    // Search is advertised even when unconfigured, so an admin can go set it
    // up.
    const isUnavailable = !isConfigured && !isSearchTool;
    const adminConfigure =
      isUnavailable && canManageActions
        ? getAdminConfigureInfo(tool, configureTooltips)
        : null;

    // A tool defined through the UI or served by MCP is named by whoever
    // created it, so its own name is all there is to show.
    const label =
      inProject && isSearchTool
        ? t("actionLineItem.projectSearch.label")
        : (builtInToolNames[tool.in_code_tool_id ?? ""] ??
          tool.display_name ??
          tool.name);

    return {
      label,
      isPreferred,
      isDisabled,
      isConfigured,
      isUnavailable,
      ownsSources,
      needsConnectors,
      hasSourcesView,
      adminConfigure,
      canManageActions,
      // Only worth saying when the pin is narrowed to some of the sources.
      sourcesNarrowed:
        hasSourcesView &&
        isPreferred &&
        sourceCounts.enabled > 0 &&
        sourceCounts.enabled < sourceCounts.total,
      rowDisabled: needsConnectors || (isUnavailable && !isPreferred),
      togglePreferred,
      toggleEnabled,
    };
  };
}

/**
 * The tools of the dropdown, as its rows. A click or Enter prefers the tool
 * for the chat. ArrowRight reaches the control at the row's end: the sources
 * of Search, or the switch that turns a tool off.
 */
export function useToolRows(tools: ToolSnapshot[]): DropdownMenuRow[] {
  const describe = useToolRowState();
  const navigation = useNavigation();
  function openSettings(views: DropdownViews, href: string) {
    // First, so the menu is not on show over the next page.
    views.close();
    // SAFETY: an admin route from `ADMIN_ROUTES` or `getAdminConfigureInfo`.
    navigation.go(href as Route);
  }
  return tools.map((tool) => {
    const state = describe(tool);
    // The settings link of a row that cannot be preferred. Such a row stays
    // a keyboard stop, so ArrowRight reaches the link.
    const settingsHref = state.needsConnectors
      ? ADMIN_ROUTES.CONNECTORS.path
      : state.rowDisabled
        ? state.adminConfigure?.href
        : undefined;
    if (settingsHref !== undefined) {
      return {
        kind: "custom",
        id: `tool-${tool.id}`,
        keywords: [state.label, tool.display_name, tool.name].filter(
          (keyword): keyword is string => !!keyword
        ),
        keepOpen: true,
        onSecondary: (views) => openSettings(views, settingsHref),
        render: (row) => <ToolLineItem tool={tool} row={row} />,
      };
    }
    return {
      kind: "custom",
      id: `tool-${tool.id}`,
      keywords: [
        state.label,
        tool.display_name,
        tool.name,
        tool.description,
      ].filter((keyword): keyword is string => !!keyword),
      selected: state.isPreferred,
      disabled: state.rowDisabled,
      onActivate: (views) => {
        if (!state.isUnavailable && state.isDisabled) {
          state.toggleEnabled(tool.id);
        }
        state.togglePreferred(tool.id);
        // A newly preferred Search goes on to its sources.
        if (state.hasSourcesView && !state.isPreferred) {
          views.push(SOURCES_VIEW);
        } else {
          views.close();
        }
      },
      onSecondary: (views) => {
        if (state.hasSourcesView) {
          views.push(SOURCES_VIEW);
        } else if (!state.isUnavailable) {
          state.toggleEnabled(tool.id);
        } else if (state.adminConfigure) {
          // A preferred tool that is not available has its settings link.
          openSettings(views, state.adminConfigure.href);
        }
      },
      render: (row) => <ToolLineItem tool={tool} row={row} />,
    };
  });
}

export interface ToolLineItemProps {
  tool: ToolSnapshot;
  row: DropdownRowState;
}

/**
 * One tool's row in the tools dropdown.
 *
 * Takes only the tool and the dropdown's row state. Everything scoped to the
 * dropdown (the agent, the chat's tool configuration, the source counts)
 * comes from {@link useToolsPopover}, and everything scoped to the user
 * (permissions, which tools are configured, whether there are connectors) is
 * a hook call here.
 */
export default function ToolLineItem({ tool, row }: ToolLineItemProps) {
  const t = useTranslations("actions");
  const navigation = useNavigation();
  const views = useDropdownViews();
  const { sourceCounts } = useToolsPopover();
  const state = useToolRowState()(tool);
  const {
    label,
    isPreferred,
    isDisabled,
    isConfigured,
    isUnavailable,
    ownsSources,
    needsConnectors,
    adminConfigure,
    canManageActions,
  } = state;

  const tooltipMessages = useMemo(
    () => ({
      descriptions: {
        [SEARCH_TOOL_ID]: t("toolsPopover.tooltips.search.description"),
        [IMAGE_GENERATION_TOOL_ID]: t(
          "toolsPopover.tooltips.imageGeneration.description"
        ),
        [WEB_SEARCH_TOOL_ID]: t("toolsPopover.tooltips.webSearch.description"),
      },
      defaultDescription: t("toolsPopover.tooltips.default.description"),
      configure: t("toolsPopover.tooltips.configureSuffix.text"),
      askAdmin: t("toolsPopover.tooltips.askAdminSuffix.text"),
    }),
    [t]
  );

  const connectorsLabel = needsConnectors
    ? t("actionLineItem.addConnectors.label")
    : t("actionLineItem.selectSearchSources.label");

  // Declared once because it renders both bare and hover-revealed, depending
  // on whether the action is already switched off.
  const toggleLabel = isDisabled
    ? t("actionLineItem.enable.label")
    : t("actionLineItem.disable.label");
  const toggleButton = (
    <Button
      icon={SvgSlash}
      onClick={noProp(() => state.toggleEnabled(tool.id))}
      prominence="internal"
      size="sm"
      aria-label={toggleLabel}
      tooltip={toggleLabel}
    />
  );

  // At most two: the enable/disable toggle and one of configure /
  // select-sources. Declared in the order they render.
  const rightActions: ToolAction[] = [];
  if (!isUnavailable && !needsConnectors) {
    rightActions.push({
      kind: "toggle",
      count: state.sourcesNarrowed ? sourceCounts : null,
    });
  }
  // Exclusive by construction: an admin link needs a tool that is not search,
  // and sources belong to search. The `else` states what was only implied.
  if (adminConfigure) {
    rightActions.push({ kind: "configure", ...adminConfigure });
  } else if (ownsSources) {
    rightActions.push({ kind: "selectSources" });
  }

  function renderRightAction(action: ToolAction) {
    switch (action.kind) {
      case "toggle":
        // The count takes the slot and reveals the toggle on hover. Without
        // it the toggle is bare once switched off, hover-revealed otherwise.
        if (action.count) {
          return (
            <Hoverable.Item
              group={HOVER_GROUP}
              variant="replace-on-hover"
              resting={
                <EnabledCount
                  enabledCount={action.count.enabled}
                  totalCount={action.count.total}
                />
              }
            >
              {toggleButton}
            </Hoverable.Item>
          );
        }
        return isDisabled ? (
          toggleButton
        ) : (
          <Hoverable.Item group={HOVER_GROUP}>{toggleButton}</Hoverable.Item>
        );
      case "configure":
        return (
          <Button
            icon={SvgSettings}
            prominence="tertiary"
            size="sm"
            tooltip={action.tooltip}
            onClick={noProp(() => {
              // First, so the menu is not on show over the next page.
              views.close();
              // SAFETY: an admin route from `getAdminConfigureInfo`.
              navigation.go(action.href as Route);
            })}
          />
        );
      case "selectSources":
        return (
          <Button
            icon={needsConnectors ? SvgSettings : SvgChevronRight}
            prominence="tertiary"
            size="sm"
            aria-label={connectorsLabel}
            tooltip={needsConnectors ? connectorsLabel : undefined}
            onClick={noProp(() => {
              if (needsConnectors) {
                views.close();
                navigation.go(ADMIN_ROUTES.CONNECTORS.path);
              } else {
                views.push(SOURCES_VIEW);
              }
            })}
          />
        );
    }
  }

  return (
    <Hoverable.Root group={HOVER_GROUP}>
      <LineItemButton
        presentational
        interaction={row.highlighted ? "hover" : "rest"}
        font="main-ui-action"
        title={label}
        icon={getIconForAction(tool)}
        rounding={2}
        state={isPreferred ? "selected" : "empty"}
        strikethrough={isDisabled}
        color={
          (isUnavailable && isPreferred) || isDisabled ? "default" : undefined
        }
        titleColor={
          (isUnavailable && isPreferred) || isDisabled ? "text-03" : undefined
        }
        disabled={state.rowDisabled}
        tooltip={
          ownsSources
            ? undefined
            : !isUnavailable
              ? markdown(
                  t("actionLineItem.preference.tooltip", {
                    description: escapeMarkdown(
                      getToolTooltip(
                        tool,
                        isConfigured,
                        canManageActions,
                        tooltipMessages
                      )
                    ),
                  })
                )
              : getToolTooltip(
                  tool,
                  isConfigured,
                  canManageActions,
                  tooltipMessages
                )
        }
        rightChildren={
          <Section gap={1} flexDirection="row">
            {rightActions.map((action) => (
              <Fragment key={action.kind}>{renderRightAction(action)}</Fragment>
            ))}
          </Section>
        }
        {...row.props}
      />
    </Hoverable.Root>
  );
}
