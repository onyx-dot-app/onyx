"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import {
  BasicModalFooter,
  Button,
  Dropdown,
  InputTypeIn,
  Modal,
  type DropdownMenuItem,
  type DropdownView,
} from "@opal/components";
import { useDebouncedValue } from "@opal/hooks";
import {
  SvgBubbleText,
  SvgChevronLeft,
  SvgFileText,
  SvgLink,
  SvgServer,
} from "@opal/icons";
import { InputVertical, Section, toast } from "@opal/layouts";
import {
  useAgentChatIntegrations,
  useMcpCompletion,
  useMcpContext,
} from "@/lib/integrations/hooks";
import { promptInsert, resourceFiles } from "@/lib/integrations/mcpContext";
import { getMcpPrompt, readMcpResource } from "@/lib/integrations/svc";
import type {
  McpCompletionRequest,
  McpContext,
  McpPrompt,
  McpResourceReadRequest,
  McpResourceTemplate,
  MemberIntegration,
} from "@/lib/integrations/types";

/** A prompt or a resource template whose arguments the user fills in. */
type ArgumentsTarget =
  | { kind: "prompt"; server: McpContext; prompt: McpPrompt }
  | { kind: "template"; server: McpContext; template: McpResourceTemplate };

interface ArgumentField {
  name: string;
  title: string;
  description: string | null;
  required: boolean;
}

function argumentFields(target: ArgumentsTarget): ArgumentField[] {
  if (target.kind === "prompt") {
    return target.prompt.arguments.map((argument) => ({
      name: argument.name,
      title: argument.title ?? argument.name,
      description: argument.description,
      required: argument.required,
    }));
  }
  return target.template.variables.map((variable) => ({
    name: variable.name,
    title: variable.name,
    description: null,
    required: variable.required,
  }));
}

function looksLikeUri(text: string): boolean {
  return /^[a-z][a-z0-9+.-]*:\S+$/i.test(text.trim());
}

interface UseMcpContextMenuProps {
  agentId: number | undefined;
  /** Attach files to the message, as an upload does. */
  onAttachFiles: (files: File[]) => void;
  /** Put a prompt's text in the composer. */
  onInsertPrompt: (text: string) => void;
  /** The chat the composer writes to now. A result that arrives after the
   * user moved to another chat is dropped. */
  currentScope: () => string;
}

/**
 * The "Add from <server>" rows of the attach menu: the resources, templates
 * and prompts of each connected MCP server of the agent.
 */
export function useMcpContextMenu({
  agentId,
  onAttachFiles,
  onInsertPrompt,
  currentScope,
}: UseMcpContextMenuProps) {
  const t = useTranslations("chat.input.mcpContext");
  const { integrations } = useAgentChatIntegrations(agentId);
  const servers = integrations.filter(
    (integration) =>
      integration.kind === "mcp" && integration.status.state === "connected"
  );
  const [browsing, setBrowsing] = useState<MemberIntegration | null>(null);
  const [search, setSearch] = useState("");
  const [argumentsTarget, setArgumentsTarget] =
    useState<ArgumentsTarget | null>(null);
  const context = useMcpContext(browsing?.id ?? null, agentId);

  function errorText(error: unknown): string {
    return error instanceof Error ? error.message : String(error);
  }

  async function attachResource(
    integrationId: number,
    request: McpResourceReadRequest
  ): Promise<void> {
    const scope = currentScope();
    try {
      const files = resourceFiles(
        await readMcpResource(integrationId, request)
      );
      if (files.length === 0) {
        toast.error(t("toasts.emptyResource"));
      } else if (currentScope() !== scope) {
        toast.error(t("toasts.chatChanged"));
      } else {
        onAttachFiles(files);
      }
    } catch (error) {
      toast.error(t("toasts.readFailed", { error: errorText(error) }));
    }
  }

  /** Reads the prompt and its linked resources, then adds them together,
   * so a send never goes out with only part of the prompt. */
  async function runPrompt(
    server: McpContext,
    prompt: McpPrompt,
    values: Record<string, string>
  ): Promise<void> {
    if (agentId === undefined) return;
    const persona_id = agentId;
    const scope = currentScope();
    try {
      const inserted = promptInsert(
        await getMcpPrompt(server.integration_id, {
          persona_id,
          name: prompt.name,
          arguments: values,
        }),
        (role) => (role === "user" ? t("roles.user") : t("roles.assistant"))
      );
      const linked = await Promise.all(
        inserted.linkedUris.map(async (uri) =>
          resourceFiles(
            await readMcpResource(server.integration_id, { persona_id, uri })
          )
        )
      );
      if (currentScope() !== scope) {
        toast.error(t("toasts.chatChanged"));
        return;
      }
      if (inserted.text) onInsertPrompt(inserted.text);
      const files = [...inserted.files, ...linked.flat()];
      if (files.length > 0) onAttachFiles(files);
    } catch (error) {
      toast.error(t("toasts.promptFailed", { error: errorText(error) }));
    }
  }

  function serverItems(server: McpContext): DropdownMenuItem[] {
    if (agentId === undefined) return [];
    const persona_id = agentId;
    const typedUri = search.trim();
    const groups: DropdownMenuItem[] = [];
    if (server.resources.length > 0) {
      groups.push({
        kind: "group",
        title: t("groups.resources"),
        items: server.resources.map((resource) => ({
          kind: "action",
          id: `resource-${resource.uri}`,
          icon: SvgFileText,
          title: resource.title ?? resource.name,
          description: resource.description ?? resource.uri,
          keywords: [resource.name, resource.uri],
          onSelect: () => {
            void attachResource(server.integration_id, {
              persona_id,
              uri: resource.uri,
            });
          },
        })),
      });
    }
    if (server.resource_templates.length > 0) {
      groups.push({
        kind: "group",
        title: t("groups.templates"),
        items: server.resource_templates.map((template) => ({
          kind: "action",
          id: `template-${template.uri_template}`,
          icon: SvgFileText,
          title: template.title ?? template.name,
          description: template.description ?? template.uri_template,
          keywords: [template.name, template.uri_template],
          onSelect: () =>
            setArgumentsTarget({ kind: "template", server, template }),
        })),
      });
    }
    if (server.prompts.length > 0) {
      groups.push({
        kind: "group",
        title: t("groups.prompts"),
        items: server.prompts.map((prompt) => ({
          kind: "action",
          id: `prompt-${prompt.name}`,
          icon: SvgBubbleText,
          title: prompt.title ?? prompt.name,
          description: prompt.description ?? undefined,
          keywords: [prompt.name],
          onSelect: () => {
            if (prompt.arguments.length === 0) {
              void runPrompt(server, prompt, {});
            } else {
              setArgumentsTarget({ kind: "prompt", server, prompt });
            }
          },
        })),
      });
    }
    return [
      // A tool can link to a resource that the server does not list.
      ...(looksLikeUri(typedUri)
        ? [
            {
              kind: "action" as const,
              id: "read-uri",
              icon: SvgLink,
              title: t("readUri.title", { uri: typedUri }),
              pinned: true,
              onSelect: () => {
                void attachResource(server.integration_id, {
                  persona_id,
                  uri: typedUri,
                });
              },
            },
          ]
        : []),
      ...groups,
    ];
  }

  function browsingView(server: MemberIntegration): DropdownView {
    const back: DropdownMenuItem = {
      kind: "action",
      id: "back",
      icon: SvgChevronLeft,
      title: server.name,
      pinned: true,
      onSelect: (views) => {
        setBrowsing(null);
        setSearch("");
        views.pop();
      },
    };
    let rows: DropdownMenuItem[];
    if (context.error) {
      rows = [
        {
          kind: "action",
          id: "error",
          // Stays on show while the user searches.
          pinned: true,
          title: t("states.error"),
          description: context.error.message,
          disabled: true,
          onSelect: () => {},
        },
      ];
    } else if (!context.data) {
      rows = [
        {
          kind: "action",
          id: "loading",
          pinned: true,
          title: t("states.loading"),
          disabled: true,
          onSelect: () => {},
        },
      ];
    } else {
      rows = serverItems(context.data);
      if (rows.length === 0) {
        rows = [
          {
            kind: "action",
            id: "empty",
            pinned: true,
            title: t("states.empty"),
            disabled: true,
            onSelect: () => {},
          },
        ];
      }
    }
    return {
      key: `mcp-${server.id}`,
      width: 80,
      search: { placeholder: t("search.placeholder"), onChange: setSearch },
      items: [back, ...rows],
    };
  }

  const items: DropdownMenuItem[] =
    servers.length === 0
      ? []
      : [
          {
            kind: "group",
            title: t("groups.servers"),
            items: servers.map((server) => ({
              kind: "action" as const,
              id: `mcp-server-${server.id}`,
              icon: SvgServer,
              title: t("addFrom.title", { server: server.name }),
              keywords: [server.name],
              onSelect: (views) => {
                setBrowsing(server);
                setSearch("");
                views.push(browsingView(server));
              },
            })),
          },
        ];
  const views: Record<string, DropdownView> = browsing
    ? { [`mcp-${browsing.id}`]: browsingView(browsing) }
    : {};

  const modal =
    argumentsTarget !== null && agentId !== undefined ? (
      <McpArgumentsModal
        target={argumentsTarget}
        agentId={agentId}
        onClose={() => setArgumentsTarget(null)}
        onSubmit={(values) => {
          const target = argumentsTarget;
          setArgumentsTarget(null);
          if (target.kind === "prompt") {
            void runPrompt(target.server, target.prompt, values);
          } else {
            void attachResource(target.server.integration_id, {
              persona_id: agentId,
              uri_template: target.template.uri_template,
              arguments: values,
            });
          }
        }}
      />
    ) : null;

  return { items, views, modal };
}

interface McpArgumentInputProps {
  target: ArgumentsTarget;
  agentId: number;
  field: ArgumentField;
  values: Record<string, string>;
  onChange: (value: string) => void;
}

/** One argument. The server's suggestions show under the field as they
 * come, unfiltered: the server decides what matches. Typed text always
 * counts, so entry by hand works too. */
function McpArgumentInput({
  target,
  agentId,
  field,
  values,
  onChange,
}: McpArgumentInputProps) {
  const t = useTranslations("chat.input.mcpContext");
  const [open, setOpen] = useState(false);
  const value = values[field.name] ?? "";
  // One request when the typing pauses, also for a change to another field.
  const settled = useDebouncedValue(values, 200);
  const typed = settled[field.name] ?? "";
  const otherValues = Object.fromEntries(
    Object.entries(settled).filter(([name]) => name !== field.name)
  );
  const request: McpCompletionRequest | null = target.server.completions
    ? {
        persona_id: agentId,
        argument_name: field.name,
        value: typed,
        context_arguments: otherValues,
        ...(target.kind === "prompt"
          ? { prompt_name: target.prompt.name }
          : { uri_template: target.template.uri_template }),
      }
    : null;
  const completion = useMcpCompletion(target.server.integration_id, request);
  const suggestions = (completion.data?.values ?? []).filter(
    (suggestion) => suggestion !== value
  );
  return (
    <InputVertical
      title={field.title}
      description={field.description ?? undefined}
      suffix={field.required ? undefined : "optional"}
    >
      <Dropdown open={open && suggestions.length > 0} onOpenChange={setOpen}>
        <Dropdown.Trigger asChild typeIn>
          <InputTypeIn
            aria-label={field.title}
            placeholder={t("arguments.placeholder", { name: field.title })}
            value={value}
            onChange={(event) => {
              onChange(event.target.value);
              setOpen(true);
            }}
          />
        </Dropdown.Trigger>
        <Dropdown.Data
          label={field.title}
          items={suggestions.map((suggestion) => ({
            kind: "action" as const,
            id: `suggestion-${suggestion}`,
            title: suggestion,
            onSelect: () => onChange(suggestion),
          }))}
        />
      </Dropdown>
    </InputVertical>
  );
}

interface McpArgumentsModalProps {
  target: ArgumentsTarget;
  agentId: number;
  onClose: () => void;
  onSubmit: (values: Record<string, string>) => void;
}

function McpArgumentsModal({
  target,
  agentId,
  onClose,
  onSubmit,
}: McpArgumentsModalProps) {
  const t = useTranslations("chat.input.mcpContext");
  const [values, setValues] = useState<Record<string, string>>({});
  const fields = argumentFields(target);
  const filled = Object.fromEntries(
    Object.entries(values).filter(([, value]) => value !== "")
  );
  const missing = fields.some(
    (field) => field.required && !(field.name in filled)
  );
  const title =
    target.kind === "prompt"
      ? (target.prompt.title ?? target.prompt.name)
      : (target.template.title ?? target.template.name);
  return (
    <Modal open onOpenChange={(open) => !open && onClose()}>
      <Modal.Content width="sm">
        <Modal.Header
          icon={target.kind === "prompt" ? SvgBubbleText : SvgFileText}
          title={title}
          description={t("arguments.description", {
            server: target.server.integration_name,
          })}
          onClose={onClose}
        />
        <Modal.Body padding={2}>
          <Section padding={2}>
            {fields.map((field) => (
              <McpArgumentInput
                key={field.name}
                target={target}
                agentId={agentId}
                field={field}
                values={values}
                onChange={(value) =>
                  setValues((previous) => ({
                    ...previous,
                    [field.name]: value,
                  }))
                }
              />
            ))}
          </Section>
        </Modal.Body>
        <Modal.Footer>
          <BasicModalFooter
            cancel={
              <Button prominence="secondary" onClick={onClose}>
                {t("arguments.cancel")}
              </Button>
            }
            submit={
              <Button disabled={missing} onClick={() => onSubmit(filled)}>
                {target.kind === "prompt"
                  ? t("arguments.usePrompt")
                  : t("arguments.attach")}
              </Button>
            }
          />
        </Modal.Footer>
      </Modal.Content>
    </Modal>
  );
}
