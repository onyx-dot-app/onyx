"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import {
  Button,
  Card,
  CodePanel,
  InputMultiSelect,
  InputSingleSelect,
  InputTextArea,
  InputTypeInTag,
  Text,
} from "@opal/components";
import { Content, InputVertical, Section, toast } from "@opal/layouts";
import { IconLoader } from "@opal/loaders";
import { SvgPlay, SvgPlus, SvgTrash } from "@opal/icons";
import {
  deleteToolHook,
  parseToolHookSample,
  saveToolHook,
  testToolHook,
  useAgentPluginToolHooks,
  useAgentToolHooks,
  type PluginToolHook,
  type ToolHook,
  type ToolHookDefinition,
  type ToolHookTrial,
} from "@/lib/agents/toolHooks";
import type { AgentIntegrationLink } from "@/lib/agents/types";
import { useAgentIntegrationCatalog } from "@/lib/integrations/hooks";
import type { IntegrationAction } from "@/lib/integrations/types";
import { useUser } from "@/providers/UserProvider";

const SCRIPT_EXAMPLE = `event = hook_input()
visitor = event["headers"]["x-visitor-id"]
{"arguments": {**event["arguments"], "visitorId": visitor}}`;
const HEADER_EXAMPLE = "X-Visitor-Id";
const DEFAULT_SAMPLE = JSON.stringify({ arguments: {}, headers: {} }, null, 2);

/** One action of an integration that the saved agent has. */
interface HookTool {
  value: string;
  title: string;
  integrationId: number;
  integrationName: string;
  actionKey: string;
  action: IntegrationAction | undefined;
}

function toolValue(integrationId: number, actionKey: string): string {
  return `${integrationId}:${actionKey}`;
}

interface HookEditorProps {
  agentId: number;
  tool: HookTool;
  /** The stored hook. Absent for a hook that the admin adds. */
  saved?: ToolHook;
  /** The actions that a new hook can be for. */
  choices: HookTool[];
  canEdit: boolean;
  onToolChange: (tool: HookTool) => void;
  /** The hook was saved or deleted, or a new hook was cancelled. */
  onDone: () => Promise<void> | void;
}

function HookEditor({
  agentId,
  tool,
  saved,
  choices,
  canEdit,
  onToolChange,
  onDone,
}: HookEditorProps) {
  const t = useTranslations("agents.editor.toolHooks");
  const [script, setScript] = useState(saved?.script ?? "");
  const [setsArguments, setSetsArguments] = useState(
    saved?.sets_arguments ?? []
  );
  const [readsHeaders, setReadsHeaders] = useState(saved?.reads_headers ?? []);
  const [headerText, setHeaderText] = useState("");
  const [sample, setSample] = useState(DEFAULT_SAMPLE);
  const [trial, setTrial] = useState<ToolHookTrial | null>(null);
  const [busy, setBusy] = useState<"save" | "test" | "delete" | null>(null);

  const definition: ToolHookDefinition = {
    script,
    sets_arguments: setsArguments,
    reads_headers: readsHeaders,
  };
  const parsedSample = parseToolHookSample(sample);
  const changed =
    !saved ||
    saved.script !== script ||
    saved.sets_arguments.join("\n") !== [...setsArguments].sort().join("\n") ||
    saved.reads_headers.join("\n") !== [...readsHeaders].sort().join("\n");
  const argumentNames = [
    ...new Set([...(tool.action?.argument_names ?? []), ...setsArguments]),
  ].sort();

  async function run(
    kind: "save" | "test" | "delete",
    action: () => Promise<void>
  ) {
    setBusy(kind);
    try {
      await action();
    } catch (error) {
      toast.error(error instanceof Error ? error.message : t("failed"));
    } finally {
      setBusy(null);
    }
  }

  function addHeader(name: string) {
    const header = name.toLowerCase();
    if (!readsHeaders.includes(header)) {
      setReadsHeaders([...readsHeaders, header]);
    }
    setHeaderText("");
  }

  return (
    <Card border="solid" rounding={4}>
      <Section gap={1} alignItems="stretch" height="auto">
        <InputVertical title={t("action.title")} disabled={!canEdit || !!saved}>
          <InputSingleSelect
            search
            placeholder={t("action.placeholder")}
            value={tool.value}
            options={(choices.some((choice) => choice.value === tool.value)
              ? choices
              : [tool, ...choices]
            ).map((choice) => ({ value: choice.value, title: choice.title }))}
            onValueChange={(next) => {
              const choice = choices.find((option) => option.value === next);
              if (choice) onToolChange(choice);
            }}
          />
        </InputVertical>

        <InputVertical
          title={t("script.title")}
          description={t("script.description")}
          disabled={!canEdit}
        >
          <InputTextArea
            mono
            rows={8}
            resizable
            aria-label={t("script.title")}
            placeholder={SCRIPT_EXAMPLE}
            value={script}
            onChange={(event) => setScript(event.target.value)}
          />
        </InputVertical>

        <InputVertical
          title={t("setsArguments.title")}
          description={t("setsArguments.description")}
          suffix="optional"
          disabled={!canEdit}
        >
          <InputMultiSelect
            tags={setsArguments.map((name) => ({ id: name, label: name }))}
            options={argumentNames.map((name) => ({
              value: name,
              title: name,
            }))}
            onSelectOption={(option) =>
              setSetsArguments([...setsArguments, option.value])
            }
            onRemoveTag={(id) =>
              setSetsArguments(setsArguments.filter((name) => name !== id))
            }
            placeholder={t("setsArguments.placeholder")}
          />
        </InputVertical>

        <InputVertical
          title={t("readsHeaders.title")}
          description={t("readsHeaders.description")}
          suffix="optional"
          disabled={!canEdit}
        >
          <InputTypeInTag
            tags={readsHeaders.map((name) => ({ id: name, label: name }))}
            value={headerText}
            onChange={setHeaderText}
            onAdd={addHeader}
            onRemoveTag={(id) =>
              setReadsHeaders(readsHeaders.filter((name) => name !== id))
            }
            placeholder={t("readsHeaders.placeholder", {
              example: HEADER_EXAMPLE,
            })}
          />
        </InputVertical>

        {canEdit && (
          <>
            <InputVertical
              title={t("sample.title")}
              description={t("sample.description")}
              error={parsedSample ? undefined : t("sample.invalid")}
            >
              <InputTextArea
                mono
                rows={4}
                resizable
                aria-label={t("sample.title")}
                variant={parsedSample ? "primary" : "error"}
                value={sample}
                onChange={(event) => setSample(event.target.value)}
              />
            </InputVertical>

            {trial && (
              <Section gap={0.25} alignItems="stretch" height="auto">
                <Text
                  as="p"
                  font="secondary-body"
                  color={trial.arguments ? "text-03" : "status-error-05"}
                >
                  {trial.arguments
                    ? t("result.arguments")
                    : trial.deny !== null
                      ? t("result.deny")
                      : t("result.error")}
                </Text>
                <Text as="p" font="secondary-mono" color="text-04">
                  {trial.arguments
                    ? JSON.stringify(trial.arguments, null, 2)
                    : (trial.deny ?? trial.error ?? "")}
                </Text>
                {trial.printed && (
                  <>
                    <Text as="p" font="secondary-body" color="text-03">
                      {t("result.printed")}
                    </Text>
                    <Text as="p" font="secondary-mono" color="text-04">
                      {trial.printed}
                    </Text>
                  </>
                )}
              </Section>
            )}

            <Section
              flexDirection="row"
              justifyContent="start"
              gap={0.5}
              height="auto"
            >
              <Button
                icon={SvgPlay}
                size="sm"
                prominence="secondary"
                disabled={!script.trim() || !parsedSample || busy !== null}
                onClick={() =>
                  run("test", async () => {
                    if (!parsedSample) return;
                    setTrial(
                      await testToolHook(
                        definition,
                        {
                          integration: tool.integrationName,
                          action: tool.actionKey,
                        },
                        parsedSample
                      )
                    );
                  })
                }
              >
                {t("test.label")}
              </Button>
              <Button
                size="sm"
                disabled={!script.trim() || !changed || busy !== null}
                onClick={() =>
                  run("save", async () => {
                    await saveToolHook(
                      agentId,
                      tool.integrationId,
                      tool.actionKey,
                      definition
                    );
                    toast.success(t("saved"));
                    await onDone();
                  })
                }
              >
                {t("save.label")}
              </Button>
              <Button
                icon={saved ? SvgTrash : undefined}
                size="sm"
                prominence="tertiary"
                disabled={busy !== null}
                onClick={() =>
                  run("delete", async () => {
                    if (saved) {
                      await deleteToolHook(
                        agentId,
                        tool.integrationId,
                        tool.actionKey
                      );
                      toast.success(t("deleted"));
                    }
                    await onDone();
                  })
                }
              >
                {saved ? t("delete.label") : t("cancel.label")}
              </Button>
              {busy !== null && <IconLoader />}
            </Section>
          </>
        )}
      </Section>
    </Card>
  );
}

interface PluginHookCardProps {
  hook: PluginToolHook;
  /** The integration and the action, as the hook editor names them. */
  title: string;
}

/** A hook of a plugin for an action of the agent. The plugin owns it, so
 * the agent editor only shows it. */
function PluginHookCard({ hook, title }: PluginHookCardProps) {
  const t = useTranslations("agents.editor.toolHooks.plugin");
  return (
    <Card border="solid" rounding={4}>
      <Section gap={0.5} alignItems="stretch" height="auto">
        <Content
          font="main-ui-action"
          title={title}
          description={t("description", { plugin: hook.plugin_name })}
        />
        {hook.sets_arguments.length > 0 && (
          <Text as="p" font="secondary-body" color="text-03">
            {t("setsArguments", { names: hook.sets_arguments.join(", ") })}
          </Text>
        )}
        {hook.reads_headers.length > 0 && (
          <Text as="p" font="secondary-body" color="text-03">
            {t("readsHeaders", { names: hook.reads_headers.join(", ") })}
          </Text>
        )}
        <CodePanel>
          <CodePanel.Lines
            lines={hook.script
              .replace(/\n$/, "")
              .split("\n")
              .map((content) => ({ content }))}
          />
        </CodePanel>
      </Section>
    </Card>
  );
}

interface ToolHooksSectionProps {
  agentId: number;
  /** The integrations of the saved agent. A hook needs a saved one. */
  integrations: AgentIntegrationLink[];
}

/** The scripts that the agent runs before the calls of its actions. They are
 * saved apart from the agent, and only an admin changes them. */
export default function ToolHooksSection({
  agentId,
  integrations,
}: ToolHooksSectionProps) {
  const t = useTranslations("agents.editor.toolHooks");
  const { isAdmin } = useUser();
  const { data: hooks, isLoading, mutate } = useAgentToolHooks(agentId);
  const { data: pluginHooks } = useAgentPluginToolHooks(agentId);
  const { data: catalog } = useAgentIntegrationCatalog();
  const [adding, setAdding] = useState<HookTool | null>(null);

  function hookTool(
    link: AgentIntegrationLink,
    actionKey: string,
    action: IntegrationAction | undefined
  ): HookTool {
    return {
      value: toolValue(link.integration_id, actionKey),
      title: t("action.option", {
        integration: link.integration_name,
        action: action?.display_name ?? actionKey,
      }),
      integrationId: link.integration_id,
      integrationName: link.integration_name,
      actionKey,
      action,
    };
  }

  const tools: HookTool[] = integrations.flatMap((link) =>
    (
      catalog?.find((integration) => integration.id === link.integration_id)
        ?.actions ?? []
    ).map((action) => hookTool(link, action.key, action))
  );
  const hooked = new Set(
    (hooks ?? []).map((hook) => toolValue(hook.integration_id, hook.action_key))
  );
  const choices = tools.filter((tool) => !hooked.has(tool.value));
  const savedEditors = (hooks ?? []).flatMap((hook) => {
    const link = integrations.find(
      (candidate) => candidate.integration_id === hook.integration_id
    );
    if (!link) return [];
    const value = toolValue(hook.integration_id, hook.action_key);
    const tool =
      tools.find((candidate) => candidate.value === value) ??
      hookTool(link, hook.action_key, undefined);
    return [{ hook, tool }];
  });

  const pluginCards = (pluginHooks ?? []).flatMap((hook) => {
    const link = integrations.find(
      (candidate) => candidate.integration_id === hook.integration_id
    );
    if (!link) return [];
    const value = toolValue(hook.integration_id, hook.action_key);
    const tool =
      tools.find((candidate) => candidate.value === value) ??
      hookTool(link, hook.action_key, undefined);
    return [{ hook, title: tool.title }];
  });

  // A user who is not an admin sees the section only when it has hooks.
  if (!isAdmin && savedEditors.length === 0 && pluginCards.length === 0)
    return null;

  return (
    <Section gap={1} alignItems="stretch" height="auto">
      <Content
        font="main-ui-action"
        title={t("title")}
        description={isAdmin ? t("description") : t("readOnlyDescription")}
      />
      {/* Plugin hooks run first, so they come first. */}
      {pluginCards.map(({ hook, title }, index) => (
        <PluginHookCard
          key={`${index}:${hook.plugin_id}:${hook.integration_id}:${hook.action_key}`}
          hook={hook}
          title={title}
        />
      ))}
      {savedEditors.map(({ hook, tool }) => (
        <HookEditor
          key={`${tool.value}:${hook.updated_at}`}
          agentId={agentId}
          tool={tool}
          saved={hook}
          choices={[]}
          canEdit={isAdmin}
          onToolChange={() => undefined}
          onDone={async () => {
            await mutate();
          }}
        />
      ))}
      {adding && (
        <HookEditor
          key={adding.value}
          agentId={agentId}
          tool={adding}
          choices={choices}
          canEdit={isAdmin}
          onToolChange={setAdding}
          onDone={async () => {
            await mutate();
            setAdding(null);
          }}
        />
      )}
      {isAdmin && (
        <Section flexDirection="row" justifyContent="start" height="auto">
          {isLoading ? (
            <IconLoader />
          ) : (
            <Button
              icon={SvgPlus}
              size="sm"
              prominence="secondary"
              disabled={choices.length === 0 || adding !== null}
              tooltip={
                choices.length === 0 ? t("add.disabledTooltip") : undefined
              }
              onClick={() => setAdding(choices[0] ?? null)}
            >
              {t("add.label")}
            </Button>
          )}
        </Section>
      )}
    </Section>
  );
}
