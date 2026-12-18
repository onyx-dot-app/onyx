"use client";

import React, {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import type { IconFunctionComponent, RichStr } from "@opal/types";
import { Fold, Line, Presence, Text, ShadowDiv } from "@opal/components";
import { SvgSparkle } from "@opal/icons";
import { formatDurationSeconds } from "@opal/time";
import { cn } from "@opal/utils";
import { useTranslations } from "next-intl";
import { useStreamingDuration } from "@/lib/timeline/useStreamingDuration";
import { Section } from "@opal/layouts";
import { TimelineRoot } from "@/lib/timeline/components/primitives/TimelineRoot";
import { MemoryTagWithTooltip } from "@/lib/timeline/components/headers/MemoryTagWithTooltip";
import type { MemoryChange } from "@/lib/timeline/chat/renderers/memory/memoryStateUtils";
import { useRevealOnOpen } from "@/lib/chatScroll/hooks";
import { useOptionalScrollContainer } from "@/lib/chatScroll/components/ScrollContainerContext";
import {
  findRunStepRow,
  RunStepOpenContext,
  type RunStepOpenState,
  useRunStepOpenState,
} from "@/lib/timeline/components/RunStep";
import type {
  TimelineEntryStatus,
  TimelineStepPosition,
} from "@/lib/timeline/types";

export interface RunCardStep {
  id: string;
  status: TimelineEntryStatus;
}

/** What the finished card adds on its right side: a memory change. */
export interface RunCardSummary {
  memoryChanges?: MemoryChange[];
}

export interface RunCardProps<S extends RunCardStep> {
  /** The run's steps, in arrival order. */
  steps: S[];
  renderStep: (step: S, position: TimelineStepPosition) => React.ReactNode;
  /** Header text while the run works. */
  workingText: string;
  /** Header text once the run is done. Defaults to how long it worked. */
  doneText?: string | RichStr;
  /**
   * Whether the run still works. Defaults to a step that streams; a run can
   * also work between steps, such as while it waits for an approval.
   */
  isActive?: boolean;
  /** Fold the run closed once text follows it. */
  autoCollapse?: boolean;
  /** When the run started, for the live timer. Defaults to its first render. */
  streamingStartTime?: number;
  /** The server's duration, shown for a run that did not work here. */
  durationSeconds?: number;
  /** The header's icon while the run works and once it is done. */
  icon?: IconFunctionComponent;
  /**
   * Play the card's entry when it mounts while its run works. Off for a card
   * that takes the place of a run's own step cards (see AgentTimeline).
   */
  appear?: boolean;
  /** Mount folded, even while the run works. */
  startFolded?: boolean;
  /**
   * Mount open, as the user's choice: it starts open even when the run
   * settled, and the fold under text leaves it open.
   */
  startOpen?: boolean;
  summary?: RunCardSummary;
  /** The run's open step ids, when the run also shows its steps elsewhere
   * (AgentTimeline's hoisted step cards). Defaults to the card's own. */
  stepOpenState?: RunStepOpenState;
}

/** The open card's step list scrolls inside this height. */
export const RUN_STEP_LIST_MAX_HEIGHT_CLASS = "max-h-[min(18rem,50dvh)]";

function distanceFromEnd(element: HTMLElement): number {
  return element.scrollHeight - element.clientHeight - element.scrollTop;
}

/**
 * How far the list should scroll to show as much of an opened step as fits:
 * the part hidden below, but no further than its top reaching the list's
 * top. A step that fits shows whole; a taller one shows its top and as much
 * of its body as the list holds.
 */
function fitDelta(list: HTMLElement, row: HTMLElement): number {
  const rowBox = row.getBoundingClientRect();
  const listBox = list.getBoundingClientRect();
  return Math.min(rowBox.bottom - listBox.bottom, rowBox.top - listBox.top);
}

/** Scrolls the list by `fitDelta`, if the row needs it. Returns whether it
 *  scrolled. */
function scrollToFit(list: HTMLElement, row: HTMLElement): boolean {
  const delta = fitDelta(list, row);
  if (delta <= 0) return false;
  list.scrollTop += delta;
  return true;
}

/**
 * Keeps the step list at its end while the run works and the user is at the
 * end; opening a step or a scroll up stops that, and closing a step at the
 * end follows again. Steps open and close as folds in a `Fold.ScrollArea`,
 * which scroll the list themselves.
 */
function useStepListScroll(
  isRunning: boolean,
  initialOpenId: string | undefined
) {
  // The list element, as state, so the effects below attach once it mounts
  // and detach once it unmounts. ShadowDiv takes a ref object, so React's
  // writes to `current` go through to the state.
  const [list, setList] = useState<HTMLDivElement | null>(null);
  const listRef = useMemo<React.RefObject<HTMLDivElement | null>>(() => {
    let current: HTMLDivElement | null = null;
    return {
      get current() {
        return current;
      },
      set current(element) {
        current = element;
        setList(element);
      },
    };
  }, []);
  const runningRef = useRef(isRunning);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- gives the step list resize observer the current run status
  useEffect(() => {
    runningRef.current = isRunning;
  }, [isRunning]);
  const atEndRef = useRef(true);
  const lastTopRef = useRef(0);

  // A card that mounts with an open step (a handover) shows the latest one
  // one time, when its list first mounts. As with a step that the user
  // opens, the list then stops following its end, so the step stays in view
  // also when it already fits.
  const pendingInitialIdRef = useRef(initialOpenId);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- scrolls to the handover step once the step list mounts
  useEffect(() => {
    const id = pendingInitialIdRef.current;
    if (!list || id === undefined) return;
    pendingInitialIdRef.current = undefined;
    const row = findRunStepRow(list, id);
    if (!row) return;
    scrollToFit(list, row);
    atEndRef.current = false;
    lastTopRef.current = list.scrollTop;
  }, [list]);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- observes the step list DOM and follows its end while the run is active
  useEffect(() => {
    if (!list) return;
    lastTopRef.current = list.scrollTop;
    const content = list.firstElementChild;
    if (!content) return;
    const observer = new ResizeObserver(() => {
      if (runningRef.current && atEndRef.current) {
        list.scrollTop = list.scrollHeight;
        // Recorded now, so a user scroll before the scroll event still reads
        // as a scroll up.
        lastTopRef.current = list.scrollTop;
      }
    });
    observer.observe(content);
    return () => observer.disconnect();
  }, [list]);

  const onScroll = useCallback(() => {
    if (!list) return;
    // Only a scroll up leaves the end: a growing step can leave the list
    // short of its end between two follow scrolls.
    // A row that closes at the end clamps the scroll down; that is no
    // scroll up, so the end is checked first.
    if (distanceFromEnd(list) <= 1) {
      atEndRef.current = true;
    } else if (list.scrollTop < lastTopRef.current) {
      atEndRef.current = false;
    }
    lastTopRef.current = list.scrollTop;
  }, [list]);

  // Opening a step stops the follow until the user scrolls back to the end.
  // Closing one at the end follows again: no scroll happens to say so.
  const onStepToggle = useCallback(
    (open: boolean) => {
      if (open) atEndRef.current = false;
      else if (list && distanceFromEnd(list) <= 1) atEndRef.current = true;
    },
    [list]
  );

  return { listRef, onScroll, onStepToggle };
}

/**
 * One run of steps as a card: the run header
 * across the top (working or finished), and the steps below it on the rail.
 * A stopped run reads as finished: the answer already says it stopped. Every run folds; it is open while it works and folds once text
 * follows it.
 */
export function RunCard<S extends RunCardStep>({
  steps,
  renderStep,
  workingText,
  doneText,
  isActive,
  autoCollapse = false,
  streamingStartTime,
  durationSeconds,
  icon = SvgSparkle,
  appear = true,
  startFolded = false,
  startOpen = false,
  summary,
  stepOpenState: sharedOpenState,
}: RunCardProps<S>) {
  const t = useTranslations("chat.messages.timeline");
  const isRunning =
    isActive ?? steps.some((step) => step.status === "streaming");
  const [isOpen, setIsOpen] = useState(
    startOpen || (isRunning && !startFolded)
  );
  // A card that arrives while its run works rises in; a saved run's card
  // appears at once.
  const [arrivedLive] = useState(appear && isRunning);
  // Steps already there when the card mounts show at once; later ones rise
  // in.
  const [initialStepIds] = useState(
    () => new Set(steps.map((step) => step.id))
  );
  const { rowRef, onToggle } = useRevealOnOpen();
  const scrollContainer = useOptionalScrollContainer();
  // Kept here, so each step's open state survives a fold of the card.
  const ownOpenState = useRunStepOpenState();
  const { openIds, setOpen } = sharedOpenState ?? ownOpenState;
  const [initialOpenId] = useState(() =>
    isOpen ? Array.from(openIds).at(-1) : undefined
  );
  const { listRef, onScroll, onStepToggle } = useStepListScroll(
    isRunning,
    initialOpenId
  );
  const stepOpenState = useMemo<RunStepOpenState>(
    () => ({
      openIds,
      contained: true,
      setOpen: (id, open) => {
        // The list scrolls for a step; the chat does not. A chat that follows
        // its end stops following, so the card's change of height does not
        // snap it to the end.
        scrollContainer?.releaseFollowing();
        onStepToggle(open);
        setOpen(id, open);
      },
    }),
    [openIds, setOpen, onStepToggle, scrollContainer]
  );
  // A card the user folded or opened keeps their choice.
  const userToggled = useRef(startOpen);
  const toggle = () => {
    userToggled.current = true;
    onToggle(!isOpen);
    setIsOpen(!isOpen);
  };

  // Fold closed once text follows; fire once so a manual re-open sticks.
  const didAutoCollapse = useRef(false);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- closes the run fold after text arrives without overriding a user toggle
  useEffect(() => {
    if (autoCollapse && !didAutoCollapse.current) {
      didAutoCollapse.current = true;
      if (!userToggled.current) setIsOpen(false);
    }
  }, [autoCollapse]);

  // Open when the run becomes active again: a run that mounted settled, or a
  // waiting card that folded under text and is reused by the first call.
  // Only on that change, so a later fold sticks.
  const wasRunning = useRef(isRunning);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- opens the run fold when a settled run starts again
  useEffect(() => {
    if (isRunning && !wasRunning.current && !userToggled.current) {
      setIsOpen(true);
    }
    wasRunning.current = isRunning;
  }, [isRunning]);

  // A run that works here is timed in the browser; a saved run shows the
  // server's duration.
  const [startedAt, setStartedAt] = useState<number | undefined>(() =>
    isRunning ? (streamingStartTime ?? Date.now()) : undefined
  );
  // A card that mounted settled starts its timer when its run starts here.
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- samples the clock when a settled card starts a run
  useEffect(() => {
    if (isRunning && startedAt === undefined) {
      setStartedAt(streamingStartTime ?? Date.now());
    }
  }, [isRunning, startedAt, streamingStartTime]);
  const elapsedSeconds = useStreamingDuration(isRunning, startedAt);
  const finishedSeconds =
    startedAt !== undefined ? Math.max(1, elapsedSeconds) : durationSeconds;

  // A run that stopped working with no steps (e.g. a wait for the user that
  // ended) has nothing to show. It leaves through Presence's exit, so it
  // fades out and its height closes, instead of vanishing.
  const visible = steps.length > 0 || isRunning;
  const foldable = steps.length > 0;

  const duration = finishedSeconds
    ? formatDurationSeconds(finishedSeconds)
    : null;
  const headerTitle = isRunning
    ? workingText
    : (doneText ??
      (duration
        ? t("thoughtDuration.label", { duration })
        : t("thoughtUnknownDuration.label")));

  return (
    <Presence show={visible} appear={arrivedLive} grow>
      <TimelineRoot ref={rowRef}>
        <Line
          // Filled while open; otherwise only on hover, as a step card is.
          filled={isOpen}
          onClick={foldable ? toggle : undefined}
          // The header's own fold button, in every state, so its step count
          // animates as it changes and it lights up with the header.
          rightChildren={
            foldable && (
              <>
                {/* A saved memory's tag, on the right so it never swaps the
                    summary. Shown on a finished card while it is folded. */}
                {!!summary?.memoryChanges?.length && (
                  <Presence show={!isRunning && !isOpen} from="end" width="fit">
                    <MemoryTagWithTooltip changes={summary.memoryChanges} />
                  </Presence>
                )}
                {/* The timer is plain text beside the button: a button label
                    animates its changes, so each tick would flash. A finished
                    run whose title says what it did keeps its time here. */}
                <Presence
                  show={
                    isRunning
                      ? isOpen && elapsedSeconds > 0
                      : doneText !== undefined && duration !== null
                  }
                  from="end"
                  width="fit"
                >
                  <div className="px-(--padding-text-4)">
                    <Text
                      as="p"
                      font="secondary-body"
                      color="text-03"
                      wordWrap="whitespace-nowrap"
                    >
                      {isRunning
                        ? formatDurationSeconds(elapsedSeconds)
                        : (duration ?? "")}
                    </Text>
                  </div>
                </Presence>
                {/* The step count is text before the chevron, so the card's
                    chevron lines up with its steps' chevrons. */}
                <div className="px-(--padding-text-4)">
                  <Text
                    as="p"
                    font="secondary-body"
                    color="text-03"
                    wordWrap="whitespace-nowrap"
                  >
                    {t("stepsButton.label", { count: steps.length })}
                  </Text>
                </div>
              </>
            )
          }
          bodyInset="edge"
          expandable
          expanded={isOpen}
          expandedContent={
            // The steps, 0.25rem apart. A step card
            // inside has no padding of its own, so its title lines up with
            // the card's own title.
            // A shadow at the top under the header, and a mask at the open
            // end, while the list scrolls. The body spans the card's edges
            // (`bodyInset="edge"`), so the shadow does too; the list pads
            // its steps by the card's padding (px-1), so they keep their
            // place.
            <ShadowDiv
              scrollContainerRef={listRef}
              onScroll={onScroll}
              className={cn(RUN_STEP_LIST_MAX_HEIGHT_CLASS, "px-1")}
              variant={{ top: "shadow", bottom: "mask" }}
            >
              <Fold.ScrollArea scrollContainerRef={listRef}>
                <RunStepOpenContext.Provider value={stepOpenState}>
                  <Section alignItems="stretch" gap={1} height="auto">
                    {steps.map((step, index) => (
                      // A step that streams in rises in, after the card opens
                      // room for it. Steps already there when the card mounts
                      // (a saved run) appear at once.
                      <Presence
                        key={step.id}
                        appear={isRunning && !initialStepIds.has(step.id)}
                        grow
                      >
                        {renderStep(step, {
                          isFirst: index === 0,
                          isLast: index === steps.length - 1,
                        })}
                      </Presence>
                    ))}
                  </Section>
                </RunStepOpenContext.Provider>
              </Fold.ScrollArea>
            </ShadowDiv>
          }
          // The card's own title, the same header a hoisted run card has.
          // It swaps when the run's state changes (working, done);
          // while working, a new activity updates the text in place, so the
          // shimmer never restarts.
          icon={icon}
          title={headerTitle}
          titleKey={isRunning ? "working" : "done"}
          shimmer={isRunning}
        />
      </TimelineRoot>
    </Presence>
  );
}

export default RunCard;
