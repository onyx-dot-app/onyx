"use client";

import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { Button, Presence } from "@opal/components";
import { SvgChevronLeft, SvgChevronRight } from "@opal/icons";
import ToolApprovalCard from "@/lib/timeline/chat/message/messageComponents/ToolApprovalCard";
import ToolConnectCard, {
  ToolBrowserSwitchCard,
} from "@/lib/timeline/chat/message/messageComponents/ToolConnectCard";
import ToolQuestionCard from "@/lib/timeline/chat/message/messageComponents/ToolQuestionCard";
import { getMultiModelLabel } from "@/lib/timeline/chat/message/multiModel";
import { useWaitingToolRequests } from "@/lib/chat/hooks";
import { isExampleRequest, useToolRequestUi } from "@/lib/chat/toolApprovals";
import { browserSwitchTarget, connectTarget } from "@/lib/chat/toolQuestions";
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

/** Show one waiting request above the composer. Approvals and questions
 * that pause a turn take priority over app and browser offers. */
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
  const waiting = useWaitingToolRequests("dock");
  // Hide offers from the pager until all blocking requests are resolved.
  const requests = useMemo(() => {
    const newestFirst = [...waiting].reverse();
    const blocking = newestFirst.filter((request) => request.kind !== "offer");
    return blocking.length > 0 ? blocking : newestFirst;
  }, [waiting]);
  const ids = requests.map((request) => request.id);
  const [selected, setSelected] = useState<DockSelection | null>(null);
  const index = dockIndex(ids, selected);
  const shown = requests[index];
  const shownId = shown?.id ?? null;
  // Keep the request on screen at its current position, so a newer request
  // waits behind it. An empty dock picks the newest next time.
  if (shownId === null) {
    if (selected !== null) setSelected(null);
  } else if (shownId !== selected?.id || index !== selected.index) {
    setSelected({ id: shownId, index });
  }
  // The card on screen. It stays after the last request leaves, so the card
  // can play its exit (`Presence`) before the dock closes.
  const [lastShown, setLastShown] = useState(shown);
  if (shown !== undefined && shown !== lastShown) setLastShown(shown);
  const nudged = useToolRequestUi((state) => state.nudge?.requestId ?? null);

  // The request the user stepped to, and which way: its card swaps in from
  // that side. A card that a decision brings in comes from the end side.
  const [stepped, setStepped] = useState<{
    id: string;
    direction: "forward" | "back";
  } | null>(null);

  // The request on screen, so its step shows that it is the one in focus.
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- publishes the shown request id to the tool request UI store
  useEffect(() => {
    useToolRequestUi.getState().setShownRequestId(shownId);
  }, [shownId]);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- clears the shown request id in the tool request UI store on unmount
  useEffect(
    () => () => useToolRequestUi.getState().setShownRequestId(null),
    []
  );

  // A blocked send or an activity row points at a request: show it, and its
  // card handles the nudge.
  const nudgedIndex = nudged === null ? -1 : ids.indexOf(nudged);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- selects the request pointed to by a nudge from the tool request UI store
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
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- records the requests that arrived with the server's chat history
  useEffect(() => {
    if (!loading) known.current = new Set(idsKey ? idsKey.split(" ") : []);
  }, [loading]);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- announces new requests after the screen reader live region mounts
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
  const mountedCard = useRef<{ id: string; element: HTMLDivElement } | null>(
    null
  );
  function focusMountedCard() {
    const card = mountedCard.current;
    if (card === null || focusOnMount.current !== card.id) return;
    focusOnMount.current = null;
    // The user can move the focus elsewhere while the cards swap.
    const focus = document.activeElement;
    const inDock =
      focus instanceof Node && dockRef.current?.contains(focus) === true;
    if (focus !== null && focus !== document.body && !inDock) return;
    (
      card.element.querySelector<HTMLElement>("[data-request-title]") ??
      card.element
    ).focus();
  }
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- moves DOM focus from a card that left the dock before paint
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
    else {
      focusOnMount.current = shownId;
      // Without a swap animation, the next card mounted in this commit.
      focusMountedCard();
    }
  }, [shownId]);
  // Steps to the newer (-1) or older (+1) request. Focus in the dock follows
  // to the new card's title.
  const step = (offset: -1 | 1) => {
    const next = requests[index + offset];
    if (next === undefined) return;
    const focus = document.activeElement;
    if (focus instanceof Node && dockRef.current?.contains(focus))
      focusOnMount.current = next.id;
    setStepped({ id: next.id, direction: offset > 0 ? "forward" : "back" });
    setSelected({ id: next.id, index: index + offset });
  };

  // The arrow keys step through the requests while the focus is in the dock,
  // except in a text field.
  const stepRef = useRef(step);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- keeps the latest step in the ref that the native dock keydown listener reads
  useLayoutEffect(() => {
    stepRef.current = step;
  });
  const dockShown = lastShown !== undefined;
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- native keydown listener on the dock DOM node, added once the dock mounts
  useEffect(() => {
    const dock = dockRef.current;
    if (dock === null) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (
        (event.key !== "ArrowLeft" && event.key !== "ArrowRight") ||
        event.altKey ||
        event.ctrlKey ||
        event.metaKey ||
        event.shiftKey ||
        // A control that moves with the arrows keeps them: a text field,
        // or a question's options. This native listener runs before the
        // control's React handler, so it cannot wait for that handler.
        (event.target instanceof HTMLElement &&
          event.target.closest(
            'input, textarea, select, [contenteditable="true"], [role="radiogroup"]'
          ))
      )
        return;
      event.preventDefault();
      // The buttons sit at logical sides, so each key steps to the button on
      // its side.
      const rtl = document.documentElement.dir === "rtl";
      const forward = (event.key === "ArrowRight") !== rtl;
      stepRef.current(forward ? 1 : -1);
    };
    dock.addEventListener("keydown", onKeyDown);
    return () => dock.removeEventListener("keydown", onKeyDown);
  }, [dockShown]);

  // The title, or the card when it marks none: never a decision that Enter
  // would submit.
  const focusCard = (id: string) => (element: HTMLDivElement | null) => {
    if (element !== null) mountedCard.current = { id, element };
    else if (mountedCard.current?.id === id) mountedCard.current = null;
    focusMountedCard();
  };

  const hasCard = shownId !== null;
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- native capture-phase pointer and click listeners on the dock DOM node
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
  const connectShown =
    lastShown.kind === "offer" ? connectTarget(lastShown.request) : null;
  const browserShown =
    lastShown.kind === "offer" ? browserSwitchTarget(lastShown.request) : null;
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
        {/* The arrows sit outside the card, so it keeps its width. */}
        <div className="relative">
          <Presence.Swap
            swapKey={lastShown.id}
            direction={
              stepped?.id === lastShown.id ? stepped.direction : "forward"
            }
            smoothResize={false}
          >
            <div
              data-dock-card=""
              inert={isExampleRequest(lastShown.id)}
              key={lastShown.id}
              ref={focusCard(lastShown.id)}
              tabIndex={-1}
              className="outline-none pb-2"
            >
              {lastShown.kind === "approval" ? (
                <ToolApprovalCard request={lastShown.request} model={model} />
              ) : connectShown ? (
                <ToolConnectCard
                  request={lastShown.request}
                  target={connectShown}
                  requester={lastShown.agentName ?? model?.displayName}
                />
              ) : browserShown ? (
                <ToolBrowserSwitchCard
                  request={lastShown.request}
                  target={browserShown}
                  requester={lastShown.agentName ?? model?.displayName}
                />
              ) : (
                <ToolQuestionCard request={lastShown.request} />
              )}
            </div>
          </Presence.Swap>
          {requests.length > 1 && (
            <>
              <div className="absolute end-full top-1/2 me-2 -translate-y-1/2">
                <Button
                  icon={SvgChevronLeft}
                  prominence="secondary"
                  size="sm"
                  rounding="full"
                  disabled={index <= 0}
                  onClick={() => step(-1)}
                  aria-label={t("previous", {
                    position: index,
                    count: requests.length,
                  })}
                  tooltip={t("previous", {
                    position: index,
                    count: requests.length,
                  })}
                />
              </div>
              <div className="absolute start-full top-1/2 ms-2 -translate-y-1/2">
                <Button
                  icon={SvgChevronRight}
                  prominence="secondary"
                  size="sm"
                  rounding="full"
                  disabled={index >= requests.length - 1}
                  onClick={() => step(1)}
                  aria-label={t("next", {
                    position: index + 2,
                    count: requests.length,
                  })}
                  tooltip={t("next", {
                    position: index + 2,
                    count: requests.length,
                  })}
                />
              </div>
            </>
          )}
        </div>
      </Presence>
    </div>
  );
}
