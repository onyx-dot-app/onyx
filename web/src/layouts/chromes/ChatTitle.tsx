"use client";

import { useTranslations } from "next-intl";
import { Section } from "@opal/layouts";
import { Badge, Dropdown, SelectButton } from "@opal/components";
import { SvgBubbleText } from "@opal/icons";
import { useChatSubagents } from "@/lib/chat/hooks";
import { subagentName, useSubagentNavigation } from "@/lib/chat/subagents";
import { useAppPosition } from "@/lib/navigation/hooks";
import { useActiveProject } from "@/lib/projects/hooks";
import useChatSessions from "@/hooks/useChatSessions";
import TitleCrumbs, { type TitleCrumb } from "@/layouts/chromes/TitleCrumbs";
import AgentAvatar from "@/refresh-components/avatars/AgentAvatar";
import { useActiveAgent, useAgent } from "@/lib/agents/hooks";
import { isAssistant } from "@/lib/agents/utils";
import type { MinimalAgent } from "@/lib/agents/types";

interface AgentCrumbProps {
  agent: MinimalAgent;
}

/** The chat's agent in the chat title. Its menu starts a new chat with the
 * agent. */
function AgentCrumb({ agent }: AgentCrumbProps) {
  const t = useTranslations("chat.appChrome.agentMenu");
  const appPosition = useAppPosition();
  return (
    <Dropdown width={60} align="start">
      <Dropdown.Trigger asChild>
        <SelectButton
          variant="select-heavy"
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
        ]}
      />
    </Dropdown>
  );
}

interface ChatTitleProps {
  sessionId: string;
}

/**
 * The chat's title, after its project or agent, and before the open subagent:
 * `project / chat / subagent` or `agent / chat`, as T3 Code. Each crumb but
 * the last links to its page; the agent crumb opens the agent's menu.
 */
export default function ChatTitle({ sessionId }: ChatTitleProps) {
  const appPosition = useAppPosition();
  // Recents and the project list name a chat; one that they have not loaded,
  // such as an old chat opened from a link, still shows its agent.
  const { currentChatSession } = useChatSessions();
  const title =
    currentChatSession?.id === sessionId ? currentChatSession.name : "";
  const project = useActiveProject();
  const activeAgent = useActiveAgent();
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
            control: <AgentCrumb agent={shownAgent} />,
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
            label:
              persona?.name ?? agent.agent_name ?? subagentName(agent.path),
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
