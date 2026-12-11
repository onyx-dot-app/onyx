"use client";

import { useTranslations } from "next-intl";
import { Presence, Text } from "@opal/components";
import { TextLoader } from "@opal/loaders";
import { useToolRequestUi, type ApprovalState } from "@/lib/chat/toolApprovals";

interface ApprovalStatusProps {
  /** The approval request, to tell whether the dock shows its card. */
  requestId: string;
  state: ApprovalState;
  /** The chat's owner decides, not this viewer. */
  owner: boolean;
}

/**
 * The state of a step's approval request, on the step's row. A waiting
 * request shimmers: grey, or blue while the dock shows its card, so the user
 * sees which step the card is for. An approved request is green, a rejected
 * one red. Every state uses one font.
 */
export default function ApprovalStatus({
  requestId,
  state,
  owner,
}: ApprovalStatusProps) {
  const t = useTranslations("chat.messages.timeline.request");
  const focused = useToolRequestUi(
    (store) => store.shownRequestId === requestId
  );
  // A new state swaps in; the grey and blue of a waiting request cross-fade
  // (`TextLoader` animates its colour).
  return (
    <Presence.Swap swapKey={state} axis="inline">
      {state === "waiting" ? (
        <TextLoader
          font="figure-small-label"
          color={focused ? "info" : "default"}
          truncate
        >
          {t(owner ? "waitingForOwnerApproval" : "waitingForApproval")}
        </TextLoader>
      ) : (
        <Text
          font="figure-small-label"
          color={state === "rejected" ? "status-error-05" : "status-success-05"}
          maxLines={1}
        >
          {t(state)}
        </Text>
      )}
    </Presence.Swap>
  );
}
