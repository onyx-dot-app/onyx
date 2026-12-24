"use client";

import { useTranslations } from "next-intl";
import { Section } from "@opal/layouts";
import { Badge, Dropdown, SelectButton } from "@opal/components";
import { SvgBubbleText, SvgX } from "@opal/icons";
import { useChatSubagents } from "@/lib/chat/hooks";
import { subagentName, useSubagentNavigation } from "@/lib/chat/subagents";
import { useAppPosition } from "@/lib/navigation/hooks";
import { useActiveProject } from "@/lib/projects/hooks";
import TitleCrumbs, { type TitleCrumb } from "@/layouts/chromes/TitleCrumbs";
import AgentAvatar from "@/refresh-components/avatars/AgentAvatar";
import {
  setAgentChip,
  useActiveAgent,
  useAgent,
  useAgentChip,
} from "@/lib/agents/hooks";
import { isAssistant } from "@/lib/agents/utils";
import type { MinimalAgent } from "@/lib/agents/types";

interface AgentCrumbProps {
  agent: MinimalAgent;
  /** Stops the `@` pick, so Onyx answers again. Absent when the chat's own
   * agent answers, as nothing then replaces it. */
  onStop?: () => void;
}

/** The current agent in the chat title. Its menu starts a new chat with the
 * agent or stops the agent, as the composer offers no other control. */
function AgentCrumb({ agent, onStop }: AgentCrumbProps) {
  const t = useTranslations("chat.appChrome.agentMenu");
  const appPosition = useAppPosition();
  return (
    <Dropdown width={60} align="start">
      <Dropdown.Trigger asChild>
        <SelectButton
          chevron
          size="md"
          icon={({ size }) => <AgentAvatar agent={agent} size={size} />}
          labelFont="main-ui-action"
          data-testid="chat-title-agent"
        >
          {agent.name}
        </SelectButton>
      </Dropdown.Trigger>
      <Dropdown.Data
        label={t("label")}
        items={[
          {
            kind: "action",
            id: "new-chat",
            icon: SvgBubbleText,
            title: t("newChat", { agent: agent.name }),
            onSelect: () => appPosition.openAgent(agent.id),
          },
          ...(onStop
            ? [
                {
                  kind: "action" as const,
                  id: "stop",
                  icon: SvgX,
                  title: t("stop", { agent: agent.name }),
                  onSelect: onStop,
                },
              ]
            : []),
        ]}
      />
    </Dropdown>
  );
}

interface ChatTitleProps {
  sessionId: string;
  title: string;
}

/**
 * The chat's title, after its project or agent, and before the open subagent:
 * `project / chat / subagent` or `agent / chat`, as T3 Code. Each crumb but
 * the last links to its page; the agent crumb opens the agent's menu.
 */
export default function ChatTitle({ sessionId, title }: ChatTitleProps) {
  const appPosition = useAppPosition();
  const project = useActiveProject();
  const activeAgent = useActiveAgent();
  const chip = useAgentChip();
  const shownAgent =
    activeAgent && !isAssistant(activeAgent) ? activeAgent : undefined;
  const tSubagent = useTranslations("chat.subagents.view");
  const { shownId, hrefFor } = useSubagentNavigation();
  const { agents } = useChatSubagents(sessionId);
  const agent = shownId
    ? agents.find((candidate) => candidate.id === shownId)
    : undefined;
  const { agent: persona } = useAgent(agent?.persona_id ?? null);

  const crumbs: TitleCrumb[] = [
    ...(project
      ? [
          {
            key: "project",
            label: project.name,
            link: appPosition.linkToProject(project.id),
            truncate: true,
          },
        ]
      : []),
    ...(shownAgent
      ? [
          {
            key: "agent",
            label: shownAgent.name,
            truncate: true,
            control: (
              <AgentCrumb
                agent={shownAgent}
                onStop={
                  chip.agent?.id === shownAgent.id
                    ? () => setAgentChip(chip.key, null)
                    : undefined
                }
              />
            ),
          },
        ]
      : []),
    ...(title
      ? [
          {
            key: "chat",
            label: title,
            link: agent ? { href: hrefFor(null) } : undefined,
            truncate: true,
          },
        ]
      : []),
    ...(agent
      ? [
          {
            key: "subagent",
            label: persona?.name ?? subagentName(agent.path),
            icon: persona && <AgentAvatar agent={persona} size={16} />,
            truncate: false,
          },
        ]
      : []),
  ];

  // An unnamed chat shows its agent alone, and nothing without one.
  if (!title && !shownAgent) return null;

  return (
    <div className="min-w-0">
      <TitleCrumbs
        crumbs={crumbs}
        trailing={
          agent ? (
            <Section width="fit" height="fit" className="ms-1">
              <Badge title={tSubagent("tag")} size={5} />
            </Section>
          ) : undefined
        }
      />
    </div>
  );
}
