"use client";

import { useId } from "react";
import { useTranslations } from "next-intl";
import { Button, InputSingleSelect, InputTypeIn, Text } from "@opal/components";
import { Content, InputPadder, Section } from "@opal/layouts";
import { IconLoader } from "@opal/loaders";
import { SvgMinusCircle, SvgPlus } from "@opal/icons";
import {
  argumentOverrideError,
  type AgentIntegrationDraft,
  type ArgumentOverrideDraft,
} from "@/lib/agents/integrations";
import { useAgentIntegrationCatalog } from "@/lib/integrations/hooks";
import type {
  AgentCatalogIntegration,
  IntegrationAction,
} from "@/lib/integrations/types";

const HEADER_EXAMPLE = "{{header.Name}}";
const VALUE_EXAMPLE = "{{header.X-Visitor-Id}}";

/** One action of an integration on the agent, as a choice in the tool select. */
interface ToolChoice {
  value: string;
  title: string;
  draftIndex: number;
  actionKey: string;
}

function toolValue(integrationId: number, actionKey: string): string {
  return `${integrationId}:${actionKey}`;
}

/** An override row with where it lives in the drafts. */
interface OverrideRow {
  draftIndex: number;
  rowIndex: number;
  draft: AgentIntegrationDraft;
  row: ArgumentOverrideDraft;
  action: IntegrationAction | undefined;
}

interface OverrideRowEditorProps {
  entry: OverrideRow;
  tools: ToolChoice[];
  catalogLoaded: boolean;
  /** Arguments of the action that other rows already set. */
  takenArguments: Set<string>;
  onToolChange: (tool: ToolChoice) => void;
  onChange: (row: ArgumentOverrideDraft) => void;
  onRemove: () => void;
}

function OverrideRowEditor({
  entry,
  tools,
  catalogLoaded,
  takenArguments,
  onToolChange,
  onChange,
  onRemove,
}: OverrideRowEditorProps) {
  const t = useTranslations("agents.editor.argumentOverrides");
  const { draft, row, action } = entry;
  const current = toolValue(draft.integration_id, row.action);
  const toolOptions = tools.some((tool) => tool.value === current)
    ? tools
    : [
        ...tools,
        {
          value: current,
          title: t("tool.option", {
            integration: draft.integration_name,
            action: action?.display_name ?? row.action,
          }),
          draftIndex: entry.draftIndex,
          actionKey: row.action,
        },
      ];
  const argumentNames = action?.argument_names ?? [];
  const argumentOptions = [
    ...(row.argument && !argumentNames.includes(row.argument)
      ? [row.argument]
      : []),
    ...argumentNames.filter(
      (name) => name === row.argument || !takenArguments.has(name)
    ),
  ].map((name) => ({ value: name, title: name }));
  const error = argumentOverrideError(row);
  const errorId = useId();
  const valueInvalid = error === "invalidPlaceholder";
  const warning = !catalogLoaded
    ? null
    : !action
      ? t("warning.actionUnavailable")
      : row.argument && !argumentNames.includes(row.argument)
        ? t("warning.argumentUnavailable")
        : null;

  return (
    <Section gap={0.5} alignItems="stretch" height="auto">
      <Section
        flexDirection="row"
        alignItems="start"
        wrap
        gap={0.5}
        height="auto"
      >
        <Section height="auto" alignItems="stretch" grow={1} basis={12}>
          <InputSingleSelect
            search
            placeholder={t("tool.placeholder")}
            value={current}
            options={toolOptions.map((tool) => ({
              value: tool.value,
              title: tool.title,
            }))}
            onValueChange={(next) => {
              const tool = toolOptions.find((option) => option.value === next);
              if (tool && tool.value !== current) onToolChange(tool);
            }}
          />
        </Section>
        <Section height="auto" alignItems="stretch" grow={1} basis={10}>
          <InputSingleSelect
            placeholder={t("argument.placeholder")}
            value={row.argument}
            isError={error === "argumentRequired" ? true : undefined}
            aria-describedby={
              error === "argumentRequired" ? errorId : undefined
            }
            options={argumentOptions}
            onValueChange={(next) => {
              if (next) onChange({ ...row, argument: next });
            }}
          />
        </Section>
        <Section height="auto" alignItems="stretch" grow={2} basis={12}>
          <InputTypeIn
            aria-label={t("value.ariaLabel")}
            aria-invalid={valueInvalid || undefined}
            aria-describedby={valueInvalid ? errorId : undefined}
            placeholder={t("value.placeholder", { example: VALUE_EXAMPLE })}
            variant={valueInvalid ? "error" : "primary"}
            value={row.value}
            onChange={(event) =>
              onChange({ ...row, value: event.target.value })
            }
          />
        </Section>
        <Button
          icon={SvgMinusCircle}
          prominence="tertiary"
          tooltip={t("remove.ariaLabel")}
          aria-label={t("remove.ariaLabel")}
          onClick={onRemove}
        />
      </Section>
      {error && (
        <Text as="p" id={errorId} font="secondary-body" color="status-error-05">
          {t(`error.${error}`, { example: HEADER_EXAMPLE })}
        </Text>
      )}
      {warning && (
        <Text as="p" font="secondary-body" color="status-warning-05">
          {warning}
        </Text>
      )}
    </Section>
  );
}

function findAction(
  catalog: AgentCatalogIntegration[],
  integrationId: number,
  actionKey: string
): IntegrationAction | undefined {
  return catalog
    .find((integration) => integration.id === integrationId)
    ?.actions.find((action) => action.key === actionKey);
}

interface ToolArgumentOverridesSectionProps {
  value: AgentIntegrationDraft[];
  onChange: (value: AgentIntegrationDraft[]) => void;
}

/** Arguments that the agent sets for the actions of its integrations. The
 * model does not see them. Each override lives on its integration draft. */
export default function ToolArgumentOverridesSection({
  value,
  onChange,
}: ToolArgumentOverridesSectionProps) {
  const t = useTranslations("agents.editor.argumentOverrides");
  const { data, isLoading } = useAgentIntegrationCatalog();
  const catalog = data ?? [];

  // An action with no arguments has nothing to override.
  const tools: ToolChoice[] = value.flatMap((draft, draftIndex) =>
    (
      catalog.find((integration) => integration.id === draft.integration_id)
        ?.actions ?? []
    )
      .filter((action) => action.argument_names.length > 0)
      .map((action) => ({
        value: toolValue(draft.integration_id, action.key),
        title: t("tool.option", {
          integration: draft.integration_name,
          action: action.display_name,
        }),
        draftIndex,
        actionKey: action.key,
      }))
  );

  const rows: OverrideRow[] = value.flatMap((draft, draftIndex) =>
    draft.argument_overrides.map((row, rowIndex) => ({
      draftIndex,
      rowIndex,
      draft,
      row,
      action: findAction(catalog, draft.integration_id, row.action),
    }))
  );

  function setOverrides(
    drafts: AgentIntegrationDraft[],
    draftIndex: number,
    update: (rows: ArgumentOverrideDraft[]) => ArgumentOverrideDraft[]
  ): AgentIntegrationDraft[] {
    return drafts.map((draft, index) =>
      index === draftIndex
        ? { ...draft, argument_overrides: update(draft.argument_overrides) }
        : draft
    );
  }

  function takenArguments(entry: OverrideRow): Set<string> {
    return new Set(
      entry.draft.argument_overrides
        .filter(
          (other, index) =>
            index !== entry.rowIndex && other.action === entry.row.action
        )
        .map((other) => other.argument)
    );
  }

  function add() {
    const tool = tools[0];
    if (!tool) return;
    onChange(
      setOverrides(value, tool.draftIndex, (current) => [
        ...current,
        { action: tool.actionKey, argument: "", value: "" },
      ])
    );
  }

  function changeRow(entry: OverrideRow, row: ArgumentOverrideDraft) {
    onChange(
      setOverrides(value, entry.draftIndex, (current) =>
        current.map((other, index) => (index === entry.rowIndex ? row : other))
      )
    );
  }

  function removeRow(entry: OverrideRow): AgentIntegrationDraft[] {
    return setOverrides(value, entry.draftIndex, (current) =>
      current.filter((_, index) => index !== entry.rowIndex)
    );
  }

  function changeTool(entry: OverrideRow, tool: ToolChoice) {
    const moved = { ...entry.row, action: tool.actionKey, argument: "" };
    if (tool.draftIndex === entry.draftIndex) {
      changeRow(entry, moved);
      return;
    }
    onChange(
      setOverrides(removeRow(entry), tool.draftIndex, (current) => [
        ...current,
        moved,
      ])
    );
  }

  return (
    <Section gap={1} alignItems="stretch" height="auto">
      <Content
        font="main-ui-action"
        title={t("title")}
        description={t("description", { example: HEADER_EXAMPLE })}
      />
      {rows.length > 0 && (
        <InputPadder>
          <Section gap={1} alignItems="stretch" height="auto">
            {rows.map((entry) => (
              <OverrideRowEditor
                key={`${entry.draft.integration_id}-${entry.rowIndex}`}
                entry={entry}
                tools={tools}
                catalogLoaded={data !== undefined}
                takenArguments={takenArguments(entry)}
                onToolChange={(tool) => changeTool(entry, tool)}
                onChange={(row) => changeRow(entry, row)}
                onRemove={() => onChange(removeRow(entry))}
              />
            ))}
          </Section>
        </InputPadder>
      )}
      <Section flexDirection="row" justifyContent="start" height="auto">
        {isLoading ? (
          <IconLoader />
        ) : (
          <Button
            icon={SvgPlus}
            size="sm"
            prominence="secondary"
            disabled={tools.length === 0}
            tooltip={tools.length === 0 ? t("add.disabledTooltip") : undefined}
            onClick={add}
          >
            {t("add.label")}
          </Button>
        )}
      </Section>
    </Section>
  );
}
