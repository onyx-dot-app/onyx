import { useEffect, useMemo, useState } from "react";
import { ScrollView, useWindowDimensions, View } from "react-native";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import type { ChatGoal, GoalAction } from "@onyx-ai/shared/contracts";
import { IDLE_GOAL_POLL_MS, latestChecklist } from "@onyx-ai/shared/utils";

import { apiFetch } from "@/api/client";
import {
  getChatSessionStatus,
  type ChatSessionStatus,
} from "@/api/chat/sessions";
import { QUERY_KEYS } from "@/api/query-keys";
import { SESSION_POLL_INTERVAL_MS } from "@/chat/constants";
import type { Message } from "@/chat/interfaces";
import { Button } from "@/components/ui/button";
import { Sheet } from "@/components/ui/sheet";
import { Text } from "@/components/ui/text";
import { watchBackgroundAgents } from "@/hooks/useChatSessionController";
import { toast } from "@/hooks/useToast";
import SvgAlertCircle from "@/icons/alert-circle";
import SvgActivitySmall from "@/icons/activity-small";
import { useSession } from "@/state/session";

const STATUS_LABELS = {
  active: "Active",
  paused: "Paused",
  blocked: "Blocked",
  budget_limited: "Work limit reached",
  complete: "Complete",
  cleared: "Cleared",
  pending: "Pending",
  in_progress: "In progress",
  completed: "Completed",
};

interface ChatActivityProps {
  sessionId: string;
  messages: Message[];
  replying: boolean;
}

export function ChatActivity({
  sessionId,
  messages,
  replying,
}: ChatActivityProps) {
  const { height } = useWindowDimensions();
  const [open, setOpen] = useState(false);
  const [goalDetailsOpen, setGoalDetailsOpen] = useState(false);
  const [checklistOpen, setChecklistOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const serverUrl = useSession((state) => state.serverUrl);
  const queryClient = useQueryClient();
  const queryKey = QUERY_KEYS.chatStatus(serverUrl, sessionId);
  const { data: status, refetch } = useQuery({
    queryKey,
    queryFn: () => getChatSessionStatus(sessionId),
    enabled: !!serverUrl,
    refetchInterval: (query) =>
      replying
        ? SESSION_POLL_INTERVAL_MS
        : query.state.data?.goal?.status === "paused" ||
            query.state.data?.goal?.status === "blocked"
          ? IDLE_GOAL_POLL_MS
          : false,
  });
  const goal = status?.goal?.status === "cleared" ? null : status?.goal;
  const steps = useMemo(
    () => latestChecklist(messages.at(-1), goal),
    [messages, goal],
  );

  const active = goal?.status === "active";
  useEffect(() => {
    if (active && !replying) {
      void watchBackgroundAgents(sessionId, serverUrl, queryClient);
    }
  }, [active, replying, sessionId, serverUrl, queryClient]);

  async function changeGoal(action: GoalAction) {
    if (!goal || status?.latest_response_id == null) return;
    setSaving(true);
    try {
      const updated = await apiFetch<ChatGoal>(
        `/chat/chat-session/${sessionId}/goal`,
        {
          method: "PATCH",
          body: {
            goal_id: goal.id,
            revision: goal.revision,
            message_id: status.latest_response_id,
            action,
          },
        },
      );
      queryClient.setQueryData<ChatSessionStatus>(
        queryKey,
        (previous) => previous && { ...previous, goal: updated },
      );
    } catch (error) {
      toast.error(
        error instanceof Error ? error.message : "Could not update this goal.",
      );
    } finally {
      void refetch();
      setSaving(false);
    }
  }

  if (!goal && steps.length === 0) return null;
  return (
    <>
      <Button
        icon={goal?.status === "blocked" ? SvgAlertCircle : SvgActivitySmall}
        prominence={active ? "secondary" : "tertiary"}
        accessibilityHint={
          goal ? `Goal · ${STATUS_LABELS[goal.status]}` : undefined
        }
        accessibilityLabel="Activity"
        onPress={() => setOpen(true)}
      />
      <Sheet title="Activity" visible={open} onClose={() => setOpen(false)}>
        <ScrollView
          style={{ maxHeight: height * 0.6 }}
          contentContainerClassName="gap-16"
        >
          {goal && (
            <View className="gap-4">
              <Text font="secondary-action">
                Goal · {STATUS_LABELS[goal.status]}
              </Text>
              <Text>{goal.objective}</Text>
              <Button
                size="sm"
                prominence="tertiary"
                onPress={() => setGoalDetailsOpen(!goalDetailsOpen)}
              >
                Goal details
              </Button>
              {goalDetailsOpen && (
                <View className="gap-4">
                  {goal.reason && <Text>{goal.reason}</Text>}
                  {goal.evidence.map((entry, index) => (
                    <Text key={index}>{entry}</Text>
                  ))}
                  <Text font="secondary-body">
                    {goal.tokens_used.toLocaleString()} of{" "}
                    {goal.token_budget.toLocaleString()} tokens used
                  </Text>
                </View>
              )}
              <View className="flex-row gap-4">
                {goal.status === "active" && (
                  <Button
                    size="sm"
                    prominence="secondary"
                    disabled={saving}
                    onPress={() => void changeGoal("pause")}
                  >
                    Pause
                  </Button>
                )}
                {(goal.status === "paused" || goal.status === "blocked") &&
                  goal.tokens_used < goal.token_budget && (
                    <Button
                      size="sm"
                      prominence="secondary"
                      disabled={saving}
                      onPress={() => void changeGoal("resume")}
                    >
                      Resume
                    </Button>
                  )}
                <Button
                  size="sm"
                  prominence="tertiary"
                  disabled={saving}
                  onPress={() => void changeGoal("clear")}
                >
                  Clear goal
                </Button>
              </View>
            </View>
          )}
          {steps.length > 0 && (
            <View className="gap-4">
              <Button
                size="sm"
                prominence="tertiary"
                onPress={() => setChecklistOpen(!checklistOpen)}
              >{`Checklist · ${steps.filter((step) => step.status === "completed").length} of ${steps.length} complete`}</Button>
              {checklistOpen &&
                steps.map(({ step, status }, index) => (
                  <Text key={index}>
                    {step} · {STATUS_LABELS[status]}
                  </Text>
                ))}
            </View>
          )}
        </ScrollView>
      </Sheet>
    </>
  );
}
