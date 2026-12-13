"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { useDndContext } from "@dnd-kit/core";
import {
  closestCenter,
  pointerWithin,
  type Active,
  type CollisionDetection,
  type DragEndEvent,
  type DragOverEvent,
  type DragStartEvent,
  type Over,
  type UniqueIdentifier,
} from "@dnd-kit/core";
import {
  hasSortableData,
  verticalListSortingStrategy,
  type SortingStrategy,
} from "@dnd-kit/sortable";
import type { ChatSession } from "@/app/app/types";
import type { Project } from "@/lib/projects/types";
import { DRAG_TYPES } from "@/lib/sidebar/constants";

/** How long a dropped chat waits for the server's lists to show its move. A
 *  move that fails or takes longer shows the server's lists as they are. */
const SETTLE_TTL_MS = 3000;

/** The id of a sidebar chat list: its drop target and its sortable context. */
export function chatListId(projectId: number | null | undefined): string {
  return projectId == null ? DRAG_TYPES.RECENTS : `project-${projectId}`;
}

/** A project's id from its chat list id; null for Recents. */
export function projectIdOfChatList(listId: string): number | null {
  if (!listId.startsWith("project-")) return null;
  const id = Number(listId.slice("project-".length));
  return Number.isInteger(id) ? id : null;
}

export function chatDragId(chatId: string): string {
  return `${DRAG_TYPES.CHAT}-${chatId}`;
}

/**
 * A chat being dragged, or dropped and waiting for the server's lists.
 * `to` is the list it shows in: the one under the pointer, or after a drop the
 * one it moves to; null keeps it in `from`.
 */
export interface ChatDragState {
  chat: ChatSession;
  from: string;
  to: string | null;
  dropped: boolean;
}

/** The list a drag entry sits in: a sortable row's context, or the list a
 *  drop target is. */
function listOf(entry: Active | Over | null): string | null {
  if (!entry) return null;
  if (hasSortableData(entry)) {
    return String(entry.data.current.sortable.containerId);
  }
  return String(entry.id);
}

function insertByRecency(
  chats: ChatSession[],
  chat: ChatSession
): ChatSession[] {
  const index = chats.findIndex(
    (other) => other.time_updated < chat.time_updated
  );
  if (index === -1) return [...chats, chat];
  return [...chats.slice(0, index), chat, ...chats.slice(index)];
}

const ChatDragContext = createContext<ChatDragState | null>(null);

export function ChatDragProvider({
  value,
  children,
}: {
  value: ChatDragState | null;
  children: ReactNode;
}) {
  return (
    <ChatDragContext.Provider value={value}>
      {children}
    </ChatDragContext.Provider>
  );
}

/**
 * A list's chats as the drag shows them: the dragged chat leaves the list it
 * came from while it is over another, and joins the one it is over at its
 * place by recency. The lists order chats by recency, so that place is where
 * it lands; sortable opens the gap under the pointer meanwhile.
 */
/** The chat drag the sidebar shows, or null. */
export function useChatDragState(): ChatDragState | null {
  return useContext(ChatDragContext);
}

/** Whether the dragged chat is over this list, which then shows a fill. The
 *  same for every list, Recents and each project alike: the list the chat came
 *  from too. */
export function useChatListHighlighted(listId: string): boolean {
  const drag = useContext(ChatDragContext);
  return drag !== null && !drag.dropped && drag.to === listId;
}

/** How long a row takes to grow in when the dragged chat joins a list, or a
 *  slot to shrink away when it leaves one, in ms. */
export const CHAT_SLOT_MS = 200;

/** Where the dragged chat left this list: a slot of its height that shrinks
 *  away there, so the rows below move up instead of jumping. */
export interface LeavingChatSlot {
  key: string;
  index: number;
}

export function useChatList(
  listId: string,
  chats: ChatSession[]
): { chats: ChatSession[]; ids: string[]; leaving: LeavingChatSlot | null } {
  const drag = useContext(ChatDragContext);
  const shown = useMemo(() => {
    if (!drag) return chats;
    const shownIn = drag.to ?? drag.from;
    const has = chats.some((chat) => chat.id === drag.chat.id);
    if (listId !== shownIn) {
      return has ? chats.filter((chat) => chat.id !== drag.chat.id) : chats;
    }
    return has ? chats : insertByRecency(chats, drag.chat);
  }, [drag, listId, chats]);
  // The sortable ids, kept while the chats stay: `useSortable` compares them
  // by reference, and a new array turns every row's transition off, so the
  // rows would jump instead of sliding.
  const ids = useMemo(() => shown.map((chat) => chatDragId(chat.id)), [shown]);

  // The dragged chat's last place in this list, and the slot it leaves there.
  // Its place is where it shows: sortable opens the gap at the row under the
  // pointer, else at the chat's own row. Leaving from there, the rows keep
  // their places as the slot shrinks.
  const { over } = useDndContext();
  const dragChatId = drag?.chat.id ?? null;
  const ownIndex =
    dragChatId === null ? -1 : shown.findIndex((c) => c.id === dragChatId);
  const overIndex = over ? ids.indexOf(String(over.id)) : -1;
  const shownIndex = ownIndex >= 0 && overIndex >= 0 ? overIndex : ownIndex;
  const [lastPlace, setLastPlace] = useState<{
    chatId: string;
    index: number;
  } | null>(null);
  const [leaving, setLeaving] = useState<LeavingChatSlot | null>(null);
  if (dragChatId === null) {
    if (lastPlace !== null) setLastPlace(null);
    if (leaving !== null) setLeaving(null);
  } else if (shownIndex >= 0) {
    if (lastPlace?.chatId !== dragChatId || lastPlace.index !== shownIndex) {
      setLastPlace({ chatId: dragChatId, index: shownIndex });
    }
    if (leaving !== null) setLeaving(null);
  } else if (lastPlace?.chatId === dragChatId && leaving === null) {
    setLeaving({
      key: `leaving-${dragChatId}-${lastPlace.index}`,
      index: lastPlace.index,
    });
  }

  return { chats: shown, ids, leaving };
}

/**
 * Re-measures the drop targets on each frame of a height animation and once
 * at its end. A row growing in or a slot shrinking moves the rows below while
 * the pointer can rest, and sortable would otherwise place the gap from the
 * places they had before. Returns a stop for the effect's cleanup.
 */
/** Re-measures every drop target, for a layout change while the pointer rests. */
export function useRemeasureDropTargets(): () => void {
  const { droppableContainers, measureDroppableContainers } = useDndContext();
  const latest = useRef({ droppableContainers, measureDroppableContainers });
  useLayoutEffect(() => {
    latest.current = { droppableContainers, measureDroppableContainers };
  });
  return useCallback(() => {
    const {
      droppableContainers: targets,
      measureDroppableContainers: measure,
    } = latest.current;
    measure([...targets.keys()]);
  }, []);
}

export function remeasureDuring(
  animation: Animation,
  measure: () => void
): () => void {
  let frame = requestAnimationFrame(function tick() {
    measure();
    if (animation.playState === "running") frame = requestAnimationFrame(tick);
  });
  animation.finished.then(measure, () => {});
  return () => cancelAnimationFrame(frame);
}

/** The slot the dragged chat leaves in a list: its height, shrinking to 0. */
function LeavingSlot() {
  const { active } = useDndContext();
  const remeasure = useRemeasureDropTargets();
  const ref = useRef<HTMLDivElement>(null);
  const [from] = useState(() => active?.rect.current.initial?.height ?? 0);
  useLayoutEffect(() => {
    const shrink = ref.current?.animate(
      // oxlint-disable-next-line react-doctor/no-layout-property-animation -- the rows below must move with the slot, as with an accordion
      [{ height: `${from}px` }, { height: "0px" }],
      { duration: CHAT_SLOT_MS, easing: "ease", fill: "forwards" }
    );
    if (!shrink) return;
    const stop = remeasureDuring(shrink, remeasure);
    return () => {
      stop();
      shrink.cancel();
    };
  }, [from, remeasure]);
  return <div ref={ref} aria-hidden style={{ height: 0 }} />;
}

/** A list's rows with the slot the dragged chat left, where it left it. */
export function withLeavingSlot(
  rows: ReactNode[],
  leaving: LeavingChatSlot | null
): ReactNode[] {
  if (!leaving) return rows;
  const at = Math.min(leaving.index, rows.length);
  return [
    ...rows.slice(0, at),
    <LeavingSlot key={leaving.key} />,
    ...rows.slice(at),
  ];
}

/**
 * Sortable's vertical strategy, with the dragged chat at its full height. A
 * row that joins a list grows in from no height, and sortable measures it
 * then; at that height the other rows would not move aside for it.
 */
export const chatListSortingStrategy: SortingStrategy = (args) => {
  const { activeIndex, activeNodeRect, rects } = args;
  const measured = rects[activeIndex];
  if (
    !measured ||
    !activeNodeRect ||
    measured.height >= activeNodeRect.height
  ) {
    return verticalListSortingStrategy(args);
  }
  const full = {
    ...measured,
    height: activeNodeRect.height,
    bottom: measured.top + activeNodeRect.height,
  };
  return verticalListSortingStrategy({
    ...args,
    rects: rects.map((rect, index) => (index === activeIndex ? full : rect)),
  });
};

function isChatListId(id: UniqueIdentifier): boolean {
  const value = String(id);
  return value === DRAG_TYPES.RECENTS || value.startsWith("project-");
}

/**
 * The drop target under the pointer, as sortable needs it to keep sorting: a
 * chat row when the pointer is on one; inside a list but on none of its rows
 * (below the last one, say), the nearest row of that list. Without that, the
 * list itself is the target and sortable puts every row back, leaving the gap
 * where the dragged chat started.
 */
export const chatCollisionDetection: CollisionDetection = (args) => {
  const hits = pointerWithin(args);
  const row = hits.find((hit) => !isChatListId(hit.id));
  if (row) return [row];
  const list = hits.find((hit) => isChatListId(hit.id));
  if (!list) return hits;
  const rows = args.droppableContainers.filter(
    (container) =>
      hasSortableData(container) &&
      String(container.data.current.sortable.containerId) === String(list.id)
  );
  if (rows.length === 0) return [list];
  return closestCenter({ ...args, droppableContainers: rows });
};

interface UseChatDragOptions {
  recents: ChatSession[];
  projects: Project[];
}

/** The sidebar's chat drag: its state for the lists, and the drag handlers. */
export function useChatDrag({ recents, projects }: UseChatDragOptions) {
  const [state, setState] = useState<ChatDragState | null>(null);

  const chatsOf = useCallback(
    (listId: string): ChatSession[] => {
      const projectId = projectIdOfChatList(listId);
      if (projectId === null) return recents;
      return projects.find((p) => p.id === projectId)?.chat_sessions ?? [];
    },
    [recents, projects]
  );

  const onDragStart = useCallback(
    (event: DragStartEvent) => {
      const from = listOf(event.active);
      if (from === null) return;
      const chat = chatsOf(from).find(
        (candidate) => chatDragId(candidate.id) === event.active.id
      );
      if (!chat) return;
      setState({ chat, from, to: null, dropped: false });
    },
    [chatsOf]
  );

  const onDragOver = useCallback((event: DragOverEvent) => {
    const to = listOf(event.over);
    setState((current) =>
      current && !current.dropped && current.to !== to
        ? { ...current, to }
        : current
    );
  }, []);

  /** The drop: the chat, where it came from and the list it was let go over. */
  const takeDrop = useCallback(
    (event: DragEndEvent) => {
      if (!state || state.dropped) return null;
      return { chat: state.chat, from: state.from, to: listOf(event.over) };
    },
    [state]
  );

  /** Where a dropped chat shows until the server's lists catch up: the list
   *  it moves to, or null to put it back where it was. */
  const settle = useCallback((to: string | null) => {
    setState((current) => {
      if (!current) return null;
      if (to === null || to === current.from) return null;
      return { ...current, to, dropped: true };
    });
  }, []);

  const cancel = useCallback(() => setState(null), []);

  // A dropped chat shows in its new list until the server's lists show it
  // there and not where it was, or until the wait runs out.
  useEffect(() => {
    if (!state?.dropped || state.to === null) return;
    const inTarget = chatsOf(state.to).some((c) => c.id === state.chat.id);
    const inSource = chatsOf(state.from).some((c) => c.id === state.chat.id);
    if (inTarget && !inSource) {
      setState(null);
      return;
    }
    const timer = setTimeout(() => setState(null), SETTLE_TTL_MS);
    return () => clearTimeout(timer);
  }, [state, chatsOf]);

  return { state, onDragStart, onDragOver, takeDrop, settle, cancel };
}
