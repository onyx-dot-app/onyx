"use client";

import { Text } from "@opal/components";
import { Section, TagList } from "@opal/layouts";
import { MinimalAgent } from "@/lib/agents/types";
import { useAgentChatIntegrations } from "@/lib/integrations/hooks";
import { integrationLogo } from "@/sections/integrations/integrationLogo";

const MAX_VISIBLE_INTEGRATIONS = 6;

export interface AgentDescriptionProps {
  agent?: MinimalAgent;
}

export default function AgentDescription({ agent }: AgentDescriptionProps) {
  // The composer reads the same list, so this adds no request.
  const { integrations } = useAgentChatIntegrations(agent?.id);

  if (!agent) return null;
  if (!agent.description && integrations.length === 0) return null;

  return (
    <Section gap={0.75}>
      {agent.description && (
        <div className="w-full min-w-0">
          <Text
            as="p"
            font="secondary-body"
            color="text-03"
            textPosition="text-center"
            wordWrap="wrap-break-word"
          >
            {agent.description}
          </Text>
        </div>
      )}
      {integrations.length > 0 && (
        <TagList
          justifyContent="center"
          maxVisible={MAX_VISIBLE_INTEGRATIONS}
          items={integrations.map((integration) => ({
            id: String(integration.id),
            label: integration.name,
            icon: integrationLogo(integration),
          }))}
        />
      )}
    </Section>
  );
}
