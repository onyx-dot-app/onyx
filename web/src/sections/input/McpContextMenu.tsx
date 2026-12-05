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
import { InputVertical, Section } from "@opal/layouts";
import {
  type McpContextActionsProps,
  useMcpCompletion,
  useMcpContext,
  useMcpContextActions,
} from "@/lib/integrations/hooks";
import type {
  McpCompletionRequest,
  McpContext,
  McpPrompt,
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

/** The value typed for `name`; a name such as "constructor" does not read
 * an inherited property. */
export function ownValue(values: Record<string, string>, name: string): string {
  return Object.hasOwn(values, name) ? values[name]! : "";
}

function looksLikeUri(text: string): boolean {
  return /^[a-z][a-z0-9+.-]*:\S+$/i.test(text.trim());
}

/**
 * The "Add from <server>" rows of the attach menu and the argument dialog:
 * the resources, templates and prompts of each connected MCP server of the
 * agent. The reads live in `useMcpContextActions`.
 */
export function useMcpContextMenu(
  props: McpContextActionsProps & {
    /** The composer's chat and agent; a change closes the dialog. */
    scope: string;
  }
) {
  const { agentId, scope } = props;
  const t = useTranslations("chat.input.mcpContext");
  const { servers, attachResource, runPrompt } = useMcpContextActions(props);
  const [browsing, setBrowsing] = useState<MemberIntegration | null>(null);
  const [search, setSearch] = useState("");
  const [argumentsTarget, setArgumentsTarget] =
    useState<ArgumentsTarget | null>(null);
  // A dialog of another chat or agent would read from the old server.
  const [openedScope, setOpenedScope] = useState(scope);
  if (openedScope !== scope) {
    setOpenedScope(scope);
    setArgumentsTarget(null);
    setBrowsing(null);
    setSearch("");
  }
  const context = useMcpContext(browsing?.id ?? null, agentId);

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
  const value = ownValue(values, field.name);
  // One request when the typing pauses, also for a change to another field.
  const settled = useDebouncedValue(values, 200);
  const typed = ownValue(settled, field.name);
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
    (field) => field.required && !Object.hasOwn(filled, field.name)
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
