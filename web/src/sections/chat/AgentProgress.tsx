import { useTranslations } from "next-intl";
import { Text } from "@opal/components";
import { Section } from "@opal/layouts";
import { IconLoader, TextLoader } from "@opal/loaders";
import { subagentName } from "@/lib/chat/subagents";
import type { useAgentWaitProgress } from "@/lib/chat/hooks";

interface AgentProgressProps {
  progress: NonNullable<ReturnType<typeof useAgentWaitProgress>>;
}

export default function AgentProgress({ progress }: AgentProgressProps) {
  const t = useTranslations("chat.messages.timeline.agentProgress");
  const tGroup = useTranslations("chat.messages.timeline.agentGroup");
  const waiting = progress.phase === "waiting" ? progress : null;
  const agent = waiting?.live.length === 1 ? waiting.live[0] : null;
  const title =
    progress.phase === "reviewing"
      ? t("reviewing")
      : progress.phase === "writing"
        ? t(progress.research ? "report" : "writing")
        : t(progress.research ? "researching" : "waiting");

  return (
    <Section
      flexDirection="row"
      alignItems="start"
      justifyContent="start"
      height="fit"
      gap={2}
      padding={[2, 2.5]}
      role="status"
    >
      <Section width="fit" height="fit" padding={[0.5, 0]}>
        <IconLoader size={16} className="text-status-info-05" />
      </Section>
      <Section alignItems="start" height="fit" gap={0.5} grow={1}>
        <Section
          flexDirection="row"
          justifyContent="start"
          height="fit"
          gap={2}
          wrap
        >
          <TextLoader font="main-ui-action" color="info">
            {title}
          </TextLoader>
          {waiting && waiting.selected.length > 1 && (
            <Text font="secondary-body" color="text-03">
              {t("finished", {
                count: waiting.selected.length - waiting.live.length,
                total: waiting.selected.length,
              })}
            </Text>
          )}
        </Section>
        {agent && (
          <Text
            as="p"
            font="secondary-body"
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
        )}
      </Section>
    </Section>
  );
}
