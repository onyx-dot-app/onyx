"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { Badge, Button, Card, MessageCard, Text } from "@opal/components";
import { ContentAction, Section } from "@opal/layouts";
import { IconLoader } from "@opal/loaders";
import type { RichStr } from "@opal/types";
import { markdown } from "@opal/utils";
import { FetchError, fetchErrorDetail } from "@/lib/fetcher";
import {
  useAdminIntegrationActions,
  useMcpCapabilities,
  useMemberActionPolicies,
} from "@/lib/integrations/hooks";
import type {
  McpPrompt,
  McpResource,
  McpResourceTemplate,
} from "@/lib/integrations/types";

// Each list shows this many rows until the user asks for all of them.
const COLLAPSED_ROWS = 8;

interface McpCapabilitiesProps {
  integrationId: number;
  serverName: string;
  scope: "admin" | "member";
  /** The server and connection that the page shows; a change reads the
   * server again. */
  version: string;
  /** Shown when the server cannot be read without a connection. */
  connectAction?: React.ReactNode;
  /** Why the viewer cannot connect here, when no connect action fits. */
  connectDescription?: string | RichStr;
  /** Whether the chat's paperclip menu lists this server for the viewer,
   * so the page can point to it. */
  inChatMenu?: boolean;
}

/**
 * What an MCP server offers: its tools, resources, resource templates and
 * prompts, and the protocol version. Resources, templates and prompts come
 * from the server; the chat adds them from the paperclip menu.
 */
export default function McpCapabilities(props: McpCapabilitiesProps) {
  const t = useTranslations("integrations.capabilities");
  return (
    <Section
      role="region"
      aria-label={t("summary.label")}
      gap={2}
      alignItems="stretch"
      height="auto"
    >
      <CapabilitiesBody {...props} />
    </Section>
  );
}

function CapabilitiesBody({
  integrationId,
  serverName,
  scope,
  version,
  connectAction,
  connectDescription,
  inChatMenu = false,
}: McpCapabilitiesProps) {
  const t = useTranslations("integrations.capabilities");
  const { data, error, isLoading, isValidating, mutate } = useMcpCapabilities(
    integrationId,
    scope,
    version
  );
  // The saved tools: the admin list, or the member's list without the
  // blocked ones. The Actions tab and the always-allow list load the same.
  const { data: adminActions } = useAdminIntegrationActions(
    scope === "admin" ? integrationId : null
  );
  const { data: memberActions } = useMemberActionPolicies(
    scope === "member" ? integrationId : null
  );
  const toolCount =
    (scope === "admin"
      ? adminActions?.actions.length
      : memberActions?.actions.filter(
          (action) =>
            action.effective_admin_policy !== "blocked" &&
            action.user_policy !== "blocked"
        ).length) ?? null;

  // A retry after an error shows the loader too.
  if (isLoading || (error && isValidating)) return <IconLoader />;
  if (error || !data) {
    const needsConnection =
      error instanceof FetchError &&
      error.info?.error_code === "CREDENTIAL_INVALID";
    return (
      <MessageCard
        variant={needsConnection ? "info" : "error"}
        title={
          needsConnection
            ? t("states.connect.title", { server: serverName })
            : t("states.error.title", { server: serverName })
        }
        // The connect action says where to connect; the server's own hint
        // can name another page.
        description={
          needsConnection
            ? connectDescription
            : (fetchErrorDetail(error) ?? undefined)
        }
        rightChildren={
          needsConnection ? (
            connectAction
          ) : (
            <Button prominence="secondary" onClick={() => void mutate()}>
              {t("states.error.retry")}
            </Button>
          )
        }
      />
    );
  }

  const contextCount =
    data.resources.length +
    data.resource_templates.length +
    data.prompts.length;

  return (
    <>
      <Section
        flexDirection="row"
        justifyContent="start"
        gap={1}
        wrap
        height="auto"
      >
        {toolCount !== null && (
          <Badge size={6} title={t("summary.tools", { count: toolCount })} />
        )}
        <Badge
          size={6}
          title={t("summary.resources", { count: data.resources.length })}
        />
        <Badge
          size={6}
          title={t("summary.templates", {
            count: data.resource_templates.length,
          })}
        />
        <Badge
          size={6}
          title={t("summary.prompts", { count: data.prompts.length })}
        />
        {data.protocol_version && (
          <Badge
            size={6}
            title={t("summary.protocol", { version: data.protocol_version })}
          />
        )}
      </Section>
      {contextCount === 0 ? (
        <Text as="p" font="secondary-body" color="text-03">
          {t("states.empty", { server: serverName })}
        </Text>
      ) : (
        <>
          {inChatMenu && (
            <Text as="p" font="secondary-body" color="text-03">
              {t("useInChat", { server: serverName })}
            </Text>
          )}
          <CapabilityList
            title={t("groups.resources")}
            rows={data.resources.map(resourceRow)}
          />
          <CapabilityList
            title={t("groups.templates")}
            rows={data.resource_templates.map(templateRow)}
          />
          <CapabilityList
            title={t("groups.prompts")}
            rows={data.prompts.map(promptRow)}
          />
        </>
      )}
    </>
  );
}

interface CapabilityRow {
  key: string;
  title: string;
  /** The URI, template or argument list, in code font. */
  detail: string | null;
  description: string | null;
}

// A server can list one URI twice, so each key has the row's position.
function resourceRow(resource: McpResource, index: number): CapabilityRow {
  return {
    key: `${index}:${resource.uri}`,
    title: resource.title || resource.name,
    detail: resource.uri,
    description: resource.description,
  };
}

function templateRow(
  template: McpResourceTemplate,
  index: number
): CapabilityRow {
  return {
    key: `${index}:${template.uri_template}`,
    title: template.title || template.name,
    detail: template.uri_template,
    description: template.description,
  };
}

function promptRow(prompt: McpPrompt, index: number): CapabilityRow {
  return {
    key: `${index}:${prompt.name}`,
    title: prompt.title || prompt.name,
    detail:
      prompt.arguments.length > 0
        ? prompt.arguments
            .map((argument) =>
              argument.required ? argument.name : `${argument.name}?`
            )
            .join(", ")
        : null,
    description: prompt.description,
  };
}

interface CapabilityListProps {
  title: string | RichStr;
  rows: CapabilityRow[];
}

function CapabilityList({ title, rows }: CapabilityListProps) {
  const t = useTranslations("integrations.capabilities");
  const [expanded, setExpanded] = useState(false);
  if (rows.length === 0) return null;
  const shown = expanded ? rows : rows.slice(0, COLLAPSED_ROWS);
  return (
    <Card padding={4}>
      <Section gap={2} alignItems="stretch" height="auto">
        <ContentAction
          font="main-ui-action"
          title={
            typeof title === "string"
              ? t("groupTitle", { title, count: rows.length })
              : markdown(
                  t("groupTitle", { title: title.raw, count: rows.length })
                )
          }
          padding={0}
        />
        <Section role="list" gap={2} alignItems="stretch" height="auto">
          {shown.map((row) => (
            <Section
              role="listitem"
              key={row.key}
              gap={0.5}
              alignItems="start"
              height="auto"
            >
              <Text as="p" font="main-ui-body" color="text-04">
                {row.title}
              </Text>
              {row.detail && (
                <Text
                  as="p"
                  font="secondary-mono"
                  color="text-03"
                  wordWrap="wrap-anywhere"
                >
                  {row.detail}
                </Text>
              )}
              {row.description && (
                <Text
                  as="p"
                  font="secondary-body"
                  color="text-03"
                  maxLines={2}
                  overflowTooltip
                >
                  {row.description}
                </Text>
              )}
            </Section>
          ))}
        </Section>
        {rows.length > COLLAPSED_ROWS && (
          <Section alignItems="start" height="auto">
            <Button
              size="sm"
              prominence="tertiary"
              onClick={() => setExpanded(!expanded)}
            >
              {expanded ? t("showFewer") : t("showAll", { count: rows.length })}
            </Button>
          </Section>
        )}
      </Section>
    </Card>
  );
}
