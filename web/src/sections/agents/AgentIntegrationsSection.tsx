"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import {
  Button,
  Card,
  Collapsible,
  Dropdown,
  IconTooltip,
  InputSingleSelect,
  MessageCard,
  Text,
  type TableColumn,
} from "@opal/components";
import { ContentAction, InputHorizontal, Section } from "@opal/layouts";
import { IconLoader } from "@opal/loaders";
import { SvgArrowUpRight, SvgMoreHorizontal, SvgTrash } from "@opal/icons";
import { useScreenSize } from "@opal/hooks";
import { useNavigation } from "@opal/navigation";
import type { LinkValue } from "@/lib/integrations/types";
import {
  effectiveSetting,
  lockReason,
  type AgentIntegrationDraft,
} from "@/lib/agents/integrations";
import { useAgentIntegrationCatalog } from "@/lib/integrations/hooks";
import type {
  AgentCatalogIntegration,
  IntegrationActionView,
} from "@/lib/integrations/types";
import { integrationDetailHref } from "@/lib/integrations/utils";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { Permission } from "@/lib/types";
import PolicyToggle from "@/sections/actions/PolicyToggle";
import { AdminNameCell } from "@/sections/customize/AdminTable";
import IntegrationActionsTable, {
  type ActionRow,
} from "@/sections/integrations/IntegrationActionsTable";
import { integrationLogo } from "@/sections/integrations/integrationLogo";

/** An action with no setting of its own uses the agent default. */
const AGENT_DEFAULT = "agent_default" as const;
type SettingChoice = LinkValue | typeof AGENT_DEFAULT;

/** The pressed policy: none for a setting that follows another setting. */
function toggleValue(value: SettingChoice) {
  return value === "allow" || value === "ask" || value === "blocked"
    ? value
    : null;
}

type AskHintKey =
  | "askHint"
  | "askHintAdminOnly"
  | "askHintAgent"
  | "askHintAgentOnly";

/** An agent Ask stays when the integration allows the action, so the hint
 * names the setting that asks. */
function askHintKey(
  fromIntegration: boolean,
  usersCanSaveAlwaysAllow: boolean
): AskHintKey {
  if (fromIntegration)
    return usersCanSaveAlwaysAllow ? "askHint" : "askHintAdminOnly";
  return usersCanSaveAlwaysAllow ? "askHintAgent" : "askHintAgentOnly";
}

interface FollowMenuProps {
  action: string;
  value: SettingChoice;
  onChange: (value: SettingChoice) => void;
}

/** The choices of an action that follow another setting. */
function FollowMenu({ action, value, onChange }: FollowMenuProps) {
  const t = useTranslations("agents.editor.integrations");
  const label = t("followSetting.label", { action });
  return (
    <Dropdown align="end" width={60}>
      <Dropdown.Trigger asChild>
        <Button
          size="sm"
          prominence="tertiary"
          icon={SvgMoreHorizontal}
          aria-label={label}
          tooltip={label}
        />
      </Dropdown.Trigger>
      <Dropdown.Data
        label={label}
        value={value === AGENT_DEFAULT || value === "inherit" ? value : ""}
        items={[
          {
            kind: "option",
            value: AGENT_DEFAULT,
            title: t("choice.agentDefault"),
          },
          { kind: "option", value: "inherit", title: t("choice.inherit") },
        ]}
        onSelect={(option) =>
          onChange(option.value === "inherit" ? "inherit" : AGENT_DEFAULT)
        }
      />
    </Dropdown>
  );
}

interface IntegrationCardProps {
  draft: AgentIntegrationDraft;
  integration: AgentCatalogIntegration | undefined;
  canManageIntegrations: boolean;
  defaultOpen: boolean;
  onChange: (draft: AgentIntegrationDraft) => void;
  onRemove: () => void;
}

function IntegrationCard({
  draft,
  integration,
  canManageIntegrations,
  defaultOpen,
  onChange,
  onRemove,
}: IntegrationCardProps) {
  const t = useTranslations("agents.editor.integrations");
  const actionsCopy = useTranslations("admin.integrations.detail.actions");
  const navigation = useNavigation();
  // On a phone, the names of the choices leave no room for the action names.
  const { isMobile } = useScreenSize();
  const name = draft.integration_name;
  // An unavailable action is hidden; its setting stays in the draft.
  const actions =
    integration?.actions.filter((action) => action.available) ?? [];

  function setAction(id: number, value: SettingChoice) {
    const { [id]: _removed, ...rest } = draft.actions;
    onChange({
      ...draft,
      actions: value === AGENT_DEFAULT ? rest : { ...rest, [id]: value },
    });
  }

  function resultCell(
    known: AgentCatalogIntegration,
    action: IntegrationActionView
  ) {
    const effective = effectiveSetting(known, action, draft);
    return (
      <Section
        flexDirection="row"
        justifyContent="start"
        alignItems="center"
        gap={0.25}
        height="auto"
      >
        <Text
          font="secondary-body"
          color="text-03"
          maxLines={1}
          overflowTooltip
        >
          {t("effective", {
            policy: effective.policy,
            source: effective.source,
          })}
        </Text>
        {lockReason(known, action) === "adminBlocked" && (
          <IconTooltip
            tooltip={t("lock.adminBlocked")}
            aria-label={t("lock.adminBlocked")}
          />
        )}
      </Section>
    );
  }

  function permissionCell(
    known: AgentCatalogIntegration,
    row: ActionRow<IntegrationActionView>
  ) {
    const value: SettingChoice = draft.actions[row.action.id] ?? AGENT_DEFAULT;
    // A saved Allow stays selectable, so the owner can move off it.
    const offerAllow =
      value === "allow" || lockReason(known, row.action) === null;
    return (
      <Section
        flexDirection="row"
        justifyContent="end"
        alignItems="center"
        gap={0.25}
        height="auto"
      >
        <PolicyToggle
          label={t("actionSetting.label", { action: row.name })}
          showLabels={!isMobile}
          value={toggleValue(value)}
          disabledValues={offerAllow ? undefined : ["allow"]}
          onChange={(next) => setAction(row.action.id, next)}
        />
        <FollowMenu
          action={row.name}
          value={value}
          onChange={(next) => setAction(row.action.id, next)}
        />
      </Section>
    );
  }

  const columns: TableColumn<ActionRow<IntegrationActionView>>[] = integration
    ? [
        {
          kind: "display",
          id: "result",
          title: t("columns.result"),
          width: { weight: 20, minWidth: 160 },
          cell: (row) => resultCell(integration, row.action),
        },
        {
          kind: "display",
          id: "permission",
          title: actionsCopy("columns.permission"),
          width: { weight: 35, minWidth: isMobile ? 152 : 312 },
          alignment: "right",
          cell: (row) => permissionCell(integration, row),
        },
      ]
    : [];

  // Each hint shows once for the integration, not once for each action.
  const askHints = new Set<AskHintKey>(
    integration
      ? actions.flatMap((action) => {
          const effective = effectiveSetting(integration, action, draft);
          return effective.policy === "ask" && !action.always_asks
            ? [
                askHintKey(
                  effective.source === "integration",
                  integration.users_can_save_always_allow
                ),
              ]
            : [];
        })
      : []
  );
  // Only an Ask of the integration links to its Actions tab.
  const integrationAsks =
    askHints.has("askHint") || askHints.has("askHintAdminOnly");
  const offerDefaultAllow =
    draft.default === "allow" ||
    (integration?.users_can_save_always_allow ?? true);
  const removeLabel = t("remove.ariaLabel", { integration: name });

  return (
    <Card
      border="solid"
      rounding={4}
      padding={4}
      role="region"
      aria-label={name}
    >
      <Collapsible.Root defaultOpen={defaultOpen}>
        <Collapsible.Header
          name={name}
          foldButton={integration ? "icon" : "none"}
          foldLabel={
            integration
              ? t("actionCount", { count: actions.length })
              : undefined
          }
          rightChildren={
            <Button
              size="sm"
              prominence="tertiary"
              icon={SvgTrash}
              tooltip={removeLabel}
              aria-label={removeLabel}
              onClick={onRemove}
            />
          }
        >
          <AdminNameCell
            icon={integration ? integrationLogo(integration) : undefined}
            title={name}
            description={
              integration
                ? (integration.description ?? undefined)
                : t("notVisible")
            }
          />
        </Collapsible.Header>
        <Collapsible.Content paddingTop={4}>
          {integration && (
            <Section gap={4} alignItems="stretch" height="auto">
              <Section gap={0.5} alignItems="stretch" height="auto">
                <ContentAction
                  font="main-ui-action"
                  title={actionsCopy("default.title")}
                  description={
                    draft.default === "inherit"
                      ? t("default.unset")
                      : actionsCopy("default.description")
                  }
                  padding={0}
                  rightChildren={
                    <Section
                      flexDirection="row"
                      alignItems="center"
                      width="auto"
                      height="auto"
                      gap={1}
                    >
                      {draft.default !== "inherit" && (
                        <Button
                          size="xs"
                          prominence="tertiary"
                          onClick={() =>
                            onChange({ ...draft, default: "inherit" })
                          }
                        >
                          {actionsCopy("default.clear")}
                        </Button>
                      )}
                      <PolicyToggle
                        label={t("defaultSetting.label", {
                          integration: name,
                        })}
                        showLabels={!isMobile}
                        value={toggleValue(draft.default)}
                        disabledValues={
                          offerDefaultAllow ? undefined : ["allow"]
                        }
                        onChange={(next) =>
                          onChange({ ...draft, default: next })
                        }
                      />
                    </Section>
                  }
                />
                {!integration.users_can_save_always_allow && (
                  <Text as="p" font="secondary-body" color="text-03">
                    {t("lock.adminFinal")}
                  </Text>
                )}
              </Section>
              {actions.length === 0 ? (
                <Text as="p" font="secondary-body" color="text-03">
                  {t("noActions")}
                </Text>
              ) : (
                <IntegrationActionsTable actions={actions} columns={columns} />
              )}
              {askHints.size > 0 && (
                <Section
                  flexDirection="row"
                  justifyContent="between"
                  alignItems="center"
                  gap={1}
                  wrap
                  height="auto"
                >
                  <Section
                    gap={0.25}
                    alignItems="start"
                    width="auto"
                    height="auto"
                  >
                    {[...askHints].map((key) => (
                      <Text
                        key={key}
                        as="p"
                        font="secondary-body"
                        color="text-03"
                      >
                        {t(key)}
                      </Text>
                    ))}
                  </Section>
                  {canManageIntegrations && integrationAsks && (
                    <Button
                      size="xs"
                      prominence="tertiary"
                      rightIcon={SvgArrowUpRight}
                      {...navigation.linkTo(
                        integrationDetailHref(integration.id, "actions")
                      )}
                    >
                      {t("openIntegration.label", { integration: name })}
                    </Button>
                  )}
                </Section>
              )}
            </Section>
          )}
        </Collapsible.Content>
      </Collapsible.Root>
    </Card>
  );
}

interface AgentIntegrationsSectionProps {
  value: AgentIntegrationDraft[];
  onChange: (value: AgentIntegrationDraft[]) => void;
}

/** The integrations of an agent, each with a setting for each action. */
export default function AgentIntegrationsSection({
  value,
  onChange,
}: AgentIntegrationsSectionProps) {
  const t = useTranslations("agents.editor.integrations");
  const { data, error, isLoading, mutate } = useAgentIntegrationCatalog();
  const { isGlobalHolder, isScopedManager } = usePermissionAuthority(
    Permission.MANAGE_ACTIONS
  );
  const canManageIntegrations = isGlobalHolder || isScopedManager;
  const catalog = data ?? [];
  const added = new Set(value.map((draft) => draft.integration_id));
  const addable = catalog.filter((option) => !added.has(option.id));
  // The integrations that the agent had when the editor opened start folded;
  // one that the user adds starts open.
  const [initial] = useState(() => added);

  function add(id: string) {
    const option = catalog.find((entry) => String(entry.id) === id);
    if (!option) return;
    onChange([
      ...value,
      {
        integration_id: option.id,
        integration_name: option.name,
        default: "inherit",
        actions: {},
        argument_overrides: [],
      },
    ]);
  }

  function replace(index: number, draft: AgentIntegrationDraft) {
    onChange(value.map((entry, i) => (i === index ? draft : entry)));
  }

  return (
    <Collapsible title={t("title")} description={t("description")}>
      <Section gap={2} alignItems="stretch" height="auto">
        <Card border="solid" rounding={4}>
          <Section alignItems="stretch" height="auto">
            {isLoading ? (
              <IconLoader />
            ) : error ? (
              <MessageCard
                variant="error"
                title={t("loadFailed")}
                rightChildren={
                  <Button prominence="secondary" onClick={() => void mutate()}>
                    {t("retry.label")}
                  </Button>
                }
              />
            ) : catalog.length === 0 && value.length === 0 ? (
              <Text as="p" font="secondary-body" color="text-03">
                {t("empty")}
              </Text>
            ) : (
              <InputHorizontal
                title={t("add.title")}
                description={t("add.description")}
                disabled={addable.length === 0}
              >
                <InputSingleSelect
                  search
                  aria-label={t("add.title")}
                  placeholder={t("add.placeholder")}
                  value=""
                  options={addable.map((option) => ({
                    value: String(option.id),
                    title: option.name,
                  }))}
                  onValueChange={add}
                />
              </InputHorizontal>
            )}
          </Section>
        </Card>
        {data && value.length > 0 && (
          <Section gap={2} alignItems="stretch" height="auto">
            {value.map((draft, index) => (
              <IntegrationCard
                key={draft.integration_id}
                draft={draft}
                integration={catalog.find(
                  (entry) => entry.id === draft.integration_id
                )}
                canManageIntegrations={canManageIntegrations}
                defaultOpen={!initial.has(draft.integration_id)}
                onChange={(next) => replace(index, next)}
                onRemove={() =>
                  onChange(
                    value.filter(
                      (entry) => entry.integration_id !== draft.integration_id
                    )
                  )
                }
              />
            ))}
          </Section>
        )}
      </Section>
    </Collapsible>
  );
}
