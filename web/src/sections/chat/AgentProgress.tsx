import { useTranslations } from "next-intl";
import { Text } from "@opal/components";
import { Section } from "@opal/layouts";
import { TextLoader } from "@opal/loaders";
import { MESSAGE_TOOLBAR_SLOT } from "@/lib/chat/layout";
import { subagentName } from "@/lib/chat/subagents";
import type { useAgentWaitProgress } from "@/lib/chat/hooks";

interface AgentProgressProps {
  progress: NonNullable<ReturnType<typeof useAgentWaitProgress>>;
}

export default function AgentProgress({ progress }: AgentProgressProps) {
  const t = useTranslations("chat.messages.timeline.agentProgress");
  const tGroup = useTranslations("chat.messages.timeline.agentGroup");
  const { live, selected, research } = progress;
  const agent = live.length === 1 ? live[0] : null;

  return (
    <Section
      flexDirection="row"
      justifyContent="start"
      height="fit"
      className={MESSAGE_TOOLBAR_SLOT}
      padding={[0, 3]}
      gap={1}
      role="status"
    >
      <Section width="auto" height="fit" shrink minWidth={0}>
        <TextLoader font="main-ui-body" truncate>
          {t(research ? "researching" : "waiting")}
        </TextLoader>
      </Section>
      {selected.length > 1 && (
        <>
          <Text font="main-ui-body" color="text-02">
            ·
          </Text>
          <Text
            font="main-ui-body"
            color="text-03"
            wordWrap="whitespace-nowrap"
          >
            {t("finished", {
              count: selected.length - live.length,
              total: selected.length,
            })}
          </Text>
        </>
      )}
      {agent && (
        <>
          <Text font="main-ui-body" color="text-02">
            ·
          </Text>
          <Section
            alignItems="stretch"
            height="fit"
            grow={1}
            basis={0}
            minWidth={4}
          >
            <Text
              as="p"
              font="main-ui-body"
              color="text-03"
              maxLines={1}
              overflowTooltip
            >
              {agent.activity_tool
                ? t("activity", {
                    name: subagentName(agent.path),
                    activity: tGroup("activity", { tool: agent.activity_tool }),
                  })
                : subagentName(agent.path)}
            </Text>
          </Section>
        </>
      )}
    </Section>
  );
}
