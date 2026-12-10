"use client";

import { useEffect, useMemo, useState } from "react";
import { useTranslations } from "next-intl";
import { Button, Text } from "@opal/components";
import { SvgChevronLeft, SvgChevronRight } from "@opal/icons";
import { Section } from "@opal/layouts";
import ToolApprovalCard from "@/lib/timeline/chat/message/messageComponents/ToolApprovalCard";
import ToolQuestionCard from "@/lib/timeline/chat/message/messageComponents/ToolQuestionCard";
import { getMultiModelLabel } from "@/lib/timeline/chat/message/multiModel";
import { useCurrentMessageTree } from "@/app/app/stores/useChatSessionStore";
import { PENDING_QUESTION } from "@/lib/chat/toolQuestions";
import {
  readDockRequests,
  toolRequestId,
  useToolRequestUi,
} from "@/lib/chat/toolApprovals";

/** The request the dock shows, and where it was in the list. */
export interface DockSelection {
  id: string;
  index: number;
}

/**
 * The position of the request to show: the newest until the user picks one.
 * The picked request keeps its place while it waits; once it leaves the
 * list, the request that takes its position shows, which is the next one.
 */
export function dockIndex(
  ids: readonly string[],
  selected: DockSelection | null
): number {
  if (selected === null) return 0;
  const index = ids.indexOf(selected.id);
  return index === -1 ? Math.min(selected.index, ids.length - 1) : index;
}

interface ToolRequestsDockProps {
  /** Model name to provider slug, for the icons of multi-model answers. */
  modelProviderLookup: Map<string, string>;
}

/**
 * The chat's requests that wait for the user, above the input bar: tool
 * approvals and questions, from every reply, its background subagents and
 * multi-model answers, newest first. It shows one request at a time; a
 * decision or an answer moves to the next one.
 */
export default function ToolRequestsDock({
  modelProviderLookup,
}: ToolRequestsDockProps) {
  const t = useTranslations("chat.requestsDock");
  const tree = useCurrentMessageTree();
  const localStatuses = useToolRequestUi((state) => state.localStatuses);
  const localAnswers = useToolRequestUi((state) => state.localAnswers);
  const nudged = useToolRequestUi((state) => state.nudge?.requestId ?? null);
  const requests = useMemo(
    () => (tree ? readDockRequests(tree, localStatuses, localAnswers) : []),
    [tree, localStatuses, localAnswers]
  );
  const ids = requests.map(toolRequestId);
  const [selected, setSelected] = useState<DockSelection | null>(null);
  const index = dockIndex(ids, selected);
  const shownId = ids[index] ?? null;

  // Once the user picked a request, keep showing it at its current position,
  // also when a newer request arrives. Until then the newest shows.
  useEffect(() => {
    if (
      selected !== null &&
      shownId !== null &&
      (shownId !== selected.id || index !== selected.index)
    )
      setSelected({ id: shownId, index });
  }, [shownId, index, selected]);

  // A blocked send or an activity row points at a request: show it, and its
  // card handles the nudge.
  const nudgedIndex = nudged === null ? -1 : ids.indexOf(nudged);
  useEffect(() => {
    if (nudged !== null && nudgedIndex !== -1)
      setSelected({ id: nudged, index: nudgedIndex });
  }, [nudged, nudgedIndex]);

  const shown = requests[index];
  if (shown === undefined) return null;
  const total = requests.length;
  const select = (next: number) => {
    const id = ids[next];
    if (id !== undefined) setSelected({ id, index: next });
  };
  return (
    <div
      data-testid="tool-requests-dock"
      role="region"
      aria-label={t("label")}
      className="max-h-[45dvh] overflow-y-auto pb-2"
    >
      <Section gap={0.5} alignItems="stretch" height="auto">
        {total > 1 && (
          <Section
            flexDirection="row"
            justifyContent="end"
            gap={0.25}
            height="auto"
          >
            <Text font="secondary-body" color="text-03" aria-live="polite">
              {t("position", { current: index + 1, total })}
            </Text>
            <Button
              icon={SvgChevronLeft}
              prominence="tertiary"
              size="xs"
              disabled={index === 0}
              aria-label={t("previous.ariaLabel")}
              tooltip={t("previous.ariaLabel")}
              onClick={() => select(index - 1)}
            />
            <Button
              icon={SvgChevronRight}
              prominence="tertiary"
              size="xs"
              disabled={index === total - 1}
              aria-label={t("next.ariaLabel")}
              tooltip={t("next.ariaLabel")}
              onClick={() => select(index + 1)}
            />
          </Section>
        )}
        {shown.kind === "approval" ? (
          <ToolApprovalCard
            key={shown.request.approval_id}
            request={shown.request}
            model={
              shown.multiModel
                ? getMultiModelLabel(shown.response, modelProviderLookup)
                : undefined
            }
          />
        ) : (
          <ToolQuestionCard
            key={shown.request.question_request_id}
            question={{
              turnIndex: shown.turnIndex,
              request: shown.request,
              status: PENDING_QUESTION,
            }}
          />
        )}
      </Section>
    </div>
  );
}
