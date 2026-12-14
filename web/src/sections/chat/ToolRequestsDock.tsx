"use client";

import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { Presence } from "@opal/components";
import ToolApprovalCard from "@/lib/timeline/chat/message/messageComponents/ToolApprovalCard";
import ToolQuestionCard from "@/lib/timeline/chat/message/messageComponents/ToolQuestionCard";
import { getMultiModelLabel } from "@/lib/timeline/chat/message/multiModel";
import { useWaitingToolRequests } from "@/lib/chat/hooks";
import { useToolRequestUi } from "@/lib/chat/toolApprovals";
import { connectTarget } from "@/lib/chat/toolQuestions";
import {
  useChatSessionStore,
  useIsFetchingChatMessages,
} from "@/app/app/stores/useChatSessionStore";

/** The request the dock shows, and where it was in the list. */
export interface DockSelection {
  id: string;
  index: number;
}

/**
 * The position of the request to show. The request on screen stays while it
 * waits, also when newer requests arrive; once it leaves the list, the
 * request that takes its position shows, which is the next one. With
 * nothing on screen, the newest shows.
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
  /** Takes the focus when a decision leaves no request in the dock. */
  onEmptied?: () => void;
}

/**
 * The chat's requests that wait for the user, above the input bar: tool
 * approvals and questions, from every reply, its background subagents and
 * multi-model answers, newest first. It shows one request at a time, each in
 * its own card; a decision or an answer swaps in the next one.
 */
export default function ToolRequestsDock(props: ToolRequestsDockProps) {
  // Each chat has its own selection and its own known requests.
  const sessionId = useChatSessionStore((state) => state.currentSessionId);
  return <ChatRequestsDock key={sessionId ?? ""} {...props} />;
}

function ChatRequestsDock({
  modelProviderLookup,
  onEmptied,
}: ToolRequestsDockProps) {
  const t = useTranslations("chat.requestsDock");
  const waiting = useWaitingToolRequests();
  const requests = useMemo(() => [...waiting].reverse(), [waiting]);
  const ids = requests.map((request) => request.id);
  const [selected, setSelected] = useState<DockSelection | null>(null);
  const index = dockIndex(ids, selected);
  const shown = requests[index];
  const shownId = shown?.id ?? null;
  // The card on screen. It stays after the last request leaves, so the card
  // can play its exit (`Presence`) before the dock closes.
  const [lastShown, setLastShown] = useState(shown);
  if (shown !== undefined && shown !== lastShown) setLastShown(shown);
  const nudged = useToolRequestUi((state) => state.nudge?.requestId ?? null);

  // Keep the request on screen at its current position, so a newer request
  // waits behind it. An empty dock picks the newest next time.
  useEffect(() => {
    if (shownId === null) {
      if (selected !== null) setSelected(null);
    } else if (shownId !== selected?.id || index !== selected.index) {
      setSelected({ id: shownId, index });
    }
  }, [shownId, index, selected]);

  // A blocked send or an activity row points at a request: show it, and its
  // card handles the nudge.
  const nudgedIndex = nudged === null ? -1 : ids.indexOf(nudged);
  useEffect(() => {
    if (nudged !== null && nudgedIndex !== -1)
      setSelected({ id: nudged, index: nudgedIndex });
  }, [nudged, nudgedIndex]);

  // Says that a new request arrived, without moving the shown one. The
  // requests that the chat's load brings are not new, also when they arrive
  // after the dock mounts.
  const loading = useIsFetchingChatMessages();
  const known = useRef<ReadonlySet<string>>(new Set(ids));
  // A new node per announcement, so the same text twice is read twice.
  const [announcement, setAnnouncement] = useState({ text: "", seq: 0 });
  const idsKey = ids.join(" ");
  useEffect(() => {
    if (!loading) known.current = new Set(idsKey ? idsKey.split(" ") : []);
  }, [loading]);
  useEffect(() => {
    const arrived = loading
      ? undefined
      : requests.find((request) => !known.current.has(request.id));
    known.current = new Set(idsKey ? idsKey.split(" ") : []);
    if (arrived !== undefined)
      setAnnouncement((previous) => ({
        text: t("announce", {
          name:
            arrived.kind === "approval"
              ? arrived.request.display_name
              : (connectTarget(arrived.request)?.name ?? t("questionName")),
        }),
        seq: previous.seq + 1,
      }));
  }, [idsKey]);

  const dockRef = useRef<HTMLDivElement>(null);
  // When the card on screen changes, the focus that it took along moves to
  // the next card's title, or to the input when none waits. The next card
  // mounts only after the old one has swapped out, so its ref takes the
  // focus (`focusCard`).
  const previousId = useRef<string | null>(null);
  const focusOnMount = useRef<string | null>(null);
  const cardMountedAt = useRef(0);
  useLayoutEffect(() => {
    const left = previousId.current;
    previousId.current = shownId;
    cardMountedAt.current = performance.now();
    if (left === null || left === shownId) return;
    const focus = document.activeElement;
    const inDock =
      focus instanceof Node && dockRef.current?.contains(focus) === true;
    if (focus !== null && focus !== document.body && !inDock) return;
    if (shownId === null) onEmptied?.();
    else focusOnMount.current = shownId;
  }, [shownId]);
  // The title, or the card when it marks none: never a decision that Enter
  // would submit.
  const focusCard = (id: string) => (element: HTMLDivElement | null) => {
    if (element === null || focusOnMount.current !== id) return;
    focusOnMount.current = null;
    // The user can move the focus elsewhere while the cards swap.
    const focus = document.activeElement;
    const inDock =
      focus instanceof Node && dockRef.current?.contains(focus) === true;
    if (focus !== null && focus !== document.body && !inDock) return;
    (
      element.querySelector<HTMLElement>("[data-request-title]") ?? element
    ).focus();
  };

  const hasCard = shownId !== null;
  useEffect(() => {
    const dock = dockRef.current;
    if (dock === null) return;
    // A press that started on the previous card belongs to it, not to the
    // card that took its place under the pointer.
    let pointerDownAt: number | null = null;
    const onPointerDown = () => {
      pointerDownAt = performance.now();
    };
    const onClick = (event: globalThis.MouseEvent) => {
      if (
        event.detail > 0 &&
        pointerDownAt !== null &&
        pointerDownAt < cardMountedAt.current
      ) {
        event.preventDefault();
        event.stopPropagation();
      }
    };
    dock.addEventListener("pointerdown", onPointerDown, true);
    dock.addEventListener("click", onClick, true);
    return () => {
      dock.removeEventListener("pointerdown", onPointerDown, true);
      dock.removeEventListener("click", onClick, true);
    };
  }, [hasCard]);

  if (lastShown === undefined) return null;
  const model = lastShown.multiModel
    ? getMultiModelLabel(lastShown.response, modelProviderLookup)
    : undefined;
  return (
    <div
      ref={dockRef}
      data-testid="tool-requests-dock"
      role="region"
      aria-label={t("label")}
    >
      <div aria-live="polite" className="sr-only">
        <span key={announcement.seq}>{announcement.text}</span>
      </div>
      {/* The first card opens the dock's height and fades in; the last
          one fades out and the height closes before the dock goes. */}
      <Presence
        show={shown !== undefined}
        appear
        grow
        onExited={() => setLastShown(undefined)}
      >
        {/* Each request has its own card: a decided one swaps out, and the
            next one swaps in. A card animates its own height as it
            unfolds; the dock sits on the input bar, so it opens upward. */}
        <Presence.Swap swapKey={lastShown.id} smoothResize={false}>
          <div
            data-dock-card=""
            key={lastShown.id}
            ref={focusCard(lastShown.id)}
            tabIndex={-1}
            className="outline-none pb-2"
          >
            {lastShown.kind === "approval" ? (
              <ToolApprovalCard request={lastShown.request} model={model} />
            ) : (
              <ToolQuestionCard
                request={lastShown.request}
                requester={model?.displayName}
              />
            )}
          </div>
        </Presence.Swap>
      </Presence>
    </div>
  );
}
