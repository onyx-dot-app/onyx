"use client";

import { useTranslations } from "next-intl";
import { Presence } from "@opal/components";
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
 * A step's waiting approval request, on the step's row: a grey shimmer, or
 * blue while the dock shows its card, so the user sees which step the card is
 * for. An approved or rejected request moves its status out leftward and
 * shows nothing (a rejected step's icon turns into a red warning).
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
  // The grey and blue of a waiting request cross-fade (`TextLoader` animates
  // its colour); a decision moves it out leftward (toward the start).
  return (
    <Presence show={state === "waiting"} from="end" to="start" width="fit">
      <TextLoader
        font="figure-small-label"
        color={focused ? "info" : "default"}
        truncate
      >
        {t(owner ? "waitingForOwnerApproval" : "waitingForApproval")}
      </TextLoader>
    </Presence>
  );
}
