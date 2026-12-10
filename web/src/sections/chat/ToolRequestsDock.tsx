"use client";

import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { Button, Text } from "@opal/components";
import { SvgChevronLeft, SvgChevronRight } from "@opal/icons";
import { Section } from "@opal/layouts";
import ToolApprovalCard from "@/lib/timeline/chat/message/messageComponents/ToolApprovalCard";
import ToolQuestionCard from "@/lib/timeline/chat/message/messageComponents/ToolQuestionCard";
import { getMultiModelLabel } from "@/lib/timeline/chat/message/multiModel";
import { useWaitingToolRequests } from "@/lib/chat/hooks";
import { useToolRequestUi } from "@/lib/chat/toolApprovals";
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

// The first control that acts on the shown request: an option of a question,
// or a decision. Header toggles and popovers carry aria-expanded.
const FIRST_ACTION = [
  '[role="radio"]',
  '[role="checkbox"]',
  "button:not([aria-expanded]):not([disabled])",
]
  .map((control) => `[data-dock-card] ${control}`)
  .join(", ");
// Arrow keys that a control inside the card uses itself.
const OWN_ARROW_KEYS =
  'input, textarea, [contenteditable="true"], [role="radiogroup"]';

interface ToolRequestsDockProps {
  /** Model name to provider slug, for the icons of multi-model answers. */
  modelProviderLookup: Map<string, string>;
  /** Takes the focus when a decision leaves no request in the dock. */
  onEmptied?: () => void;
}

/**
 * The chat's requests that wait for the user, above the input bar: tool
 * approvals and questions, from every reply, its background subagents and
 * multi-model answers, newest first. It shows one request at a time; a
 * decision or an answer moves to the next one.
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
  const nudged = useToolRequestUi((state) => state.nudge?.requestId ?? null);

  // Keep the request on screen at its current position, so a newer request
  // only changes the count. An empty dock picks the newest next time.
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
              : t("questionName"),
        }),
        seq: previous.seq + 1,
      }));
  }, [idsKey]);

  const dockRef = useRef<HTMLDivElement>(null);
  // When the card on screen changes, the focus that it took along moves to
  // the next card's first action, or to the input when none waits.
  const previousId = useRef<string | null>(null);
  const cardMountedAt = useRef(0);
  useLayoutEffect(() => {
    const left = previousId.current;
    previousId.current = shownId;
    cardMountedAt.current = performance.now();
    if (left === null || left === shownId) return;
    const focus = document.activeElement;
    if (focus !== null && focus !== document.body) return;
    if (shownId === null) onEmptied?.();
    else dockRef.current?.querySelector<HTMLElement>(FIRST_ACTION)?.focus();
  }, [shownId]);

  // The dock's delegated listeners read the list as it shows now.
  const showing = useRef({ ids, index });
  useLayoutEffect(() => {
    showing.current = { ids, index };
  });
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
    // Left and right move between the requests, unless a control in the
    // card uses the arrow keys itself.
    const onKeyDown = (event: globalThis.KeyboardEvent) => {
      if (
        event.defaultPrevented ||
        (event.key !== "ArrowLeft" && event.key !== "ArrowRight") ||
        (event.target instanceof Element &&
          event.target.closest(OWN_ARROW_KEYS))
      )
        return;
      const { ids: current, index: at } = showing.current;
      const rtl = getComputedStyle(dock).direction === "rtl";
      const next = (event.key === "ArrowRight") !== rtl ? at + 1 : at - 1;
      const id = current[next];
      if (id === undefined) return;
      event.preventDefault();
      setSelected({ id, index: next });
    };
    dock.addEventListener("pointerdown", onPointerDown, true);
    dock.addEventListener("click", onClick, true);
    dock.addEventListener("keydown", onKeyDown);
    return () => {
      dock.removeEventListener("pointerdown", onPointerDown, true);
      dock.removeEventListener("click", onClick, true);
      dock.removeEventListener("keydown", onKeyDown);
    };
  }, [hasCard]);

  if (shown === undefined) return null;
  const total = requests.length;
  const select = (next: number) => {
    const id = ids[next];
    if (id !== undefined) setSelected({ id, index: next });
  };
  return (
    <div
      ref={dockRef}
      data-testid="tool-requests-dock"
      role="region"
      aria-label={t("label")}
      className="pb-2"
    >
      <div aria-live="polite" className="sr-only">
        <span key={announcement.seq}>{announcement.text}</span>
      </div>
      <Section gap={0.5} alignItems="stretch" height="auto">
        {total > 1 && (
          <Section
            flexDirection="row"
            justifyContent="end"
            gap={0.25}
            height="auto"
          >
            <Text font="secondary-body" color="text-03">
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
        <div data-dock-card="" key={shown.id}>
          {shown.kind === "approval" ? (
            <ToolApprovalCard
              request={shown.request}
              model={
                shown.multiModel
                  ? getMultiModelLabel(shown.response, modelProviderLookup)
                  : undefined
              }
            />
          ) : (
            <ToolQuestionCard request={shown.request} />
          )}
        </div>
      </Section>
    </div>
  );
}
