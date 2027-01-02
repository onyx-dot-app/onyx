import { Text } from "@opal/components";
import { Section } from "@opal/layouts";
import type { AnswerAgent, MinimalAgent } from "@/lib/agents/types";
import { DEFAULT_AGENT_ID } from "@/lib/constants";
import { useSettings } from "@/lib/settings/hooks";
import AgentAvatar from "@/refresh-components/avatars/AgentAvatar";

/** A saved answer's agent that the viewer cannot load (deleted, or no
 * access) has no image to fetch, so it shows its initial. */
export function withLoadableImage(
  agent: AnswerAgent,
  agents: readonly MinimalAgent[]
): AnswerAgent {
  return agent.uploaded_image_id &&
    !agents.some((loaded) => loaded.id === agent.id)
    ? { ...agent, uploaded_image_id: undefined }
    : agent;
}

interface AnswerAgentLabelProps {
  agent: AnswerAgent;
  /** Shows the Assistant's label too, as after other agents' answers. */
  showDefault?: boolean;
}

/** The avatar and name of the agent that wrote an answer, above it. The
 * Assistant writes plain answers, so it has no label unless other agents
 * answered first. */
export default function AnswerAgentLabel({
  agent,
  showDefault = false,
}: AnswerAgentLabelProps) {
  const { appName } = useSettings();
  if (agent.id === DEFAULT_AGENT_ID && !showDefault) return null;
  // The Assistant answers as the product, as approval cards name it.
  const name = agent.id === DEFAULT_AGENT_ID ? appName : agent.name;
  return (
    <Section
      flexDirection="row"
      justifyContent="start"
      alignItems="center"
      width="full"
      gap={1.5}
      padding={[0, 0, 2, 0]}
      data-testid="answer-agent"
    >
      <AgentAvatar agent={agent} size={16} />
      <Text
        as="p"
        font="secondary-action"
        color="text-03"
        maxLines={1}
        overflowTooltip
      >
        {name}
      </Text>
    </Section>
  );
}
