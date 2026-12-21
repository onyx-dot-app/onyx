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

/** The sortable context of the project rows. Not a chat list id. */
export const PROJECT_ORDER_LIST_ID = "projects";

const PROJECT_ORDER_PREFIX = `${DRAG_TYPES.PROJECT_ORDER}-`;

/** The id a project row is dragged by, to a new place among the projects.
 *  The row is also its chat list's drop target, under `chatListId`. */
export function projectOrderDragId(projectId: number): string {
  return `${PROJECT_ORDER_PREFIX}${projectId}`;
}

/** The project of a project row's drag id; null for any other id. */
export function projectIdOfOrderDrag(id: UniqueIdentifier): number | null {
  const value = String(id);
  if (!value.startsWith(PROJECT_ORDER_PREFIX)) return null;
  const projectId = Number(value.slice(PROJECT_ORDER_PREFIX.length));
  return Number.isInteger(projectId) ? projectId : null;
}

export function chatDragId(chatId: string): string {
  return `${DRAG_TYPES.CHAT}-${chatId}`;
}

/** The chat being dragged. `to` is the list under the pointer; null keeps
 *  the chat in `from`. */
export interface ChatDrag {
  chat: ChatSession;
  from: string;
  to: string | null;
}

/** A dropped chat that shows in `to` until the server's lists show it there.
 *  `id` identifies the move, so a late failure ends only its own move. */
export interface ChatMove {
  id: number;
  chat: ChatSession;
  from: string;
  to: string;
  until: number;
}

/** What the sidebar's lists show: the active drag and the pending moves. */
export interface ChatDragState {
  drag: ChatDrag | null;
  moves: ChatMove[];
}

const NO_CHAT_DRAG: ChatDragState = { drag: null, moves: [] };

/** The list a drag entry sits in: a sortable row's context, or the list a
 *  drop target is. */
function listOf(entry: Active | Over | null): string | null {
  if (!entry) return null;
  if (hasSortableData(entry)) {
    return String(entry.data.current.sortable.containerId);
  }
  return String(entry.id);
}

/** A list's chats with `chat` shown only in the list `shownIn`. Returns the
 *  same array when nothing changes. */
function placeChat(
  chats: ChatSession[],
  listId: string,
  chat: ChatSession,
  shownIn: string
): ChatSession[] {
  const has = chats.some((other) => other.id === chat.id);
  if (listId !== shownIn) {
    return has ? chats.filter((other) => other.id !== chat.id) : chats;
  }
  return has ? chats : insertByRecency(chats, chat);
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

const ChatDragContext = createContext<ChatDragState>(NO_CHAT_DRAG);

// dnd-kit's own context (`useDndContext`) has a new value on each pointer
// move of a drag, so a component that reads it renders on each move. A chat
// row must not: a sidebar can hold hundreds of them. The lists and the rows
// read these two instead. The row the dragged chat is over changes only when
// the pointer crosses a row, and the measure function never changes.
const ChatDragOverContext = createContext<string | null>(null);
interface DropTargetsMeasure {
  /** Measures the drop targets with the function last given to `use`. */
  run: () => void;
  use: (measure: () => void) => void;
}

function createDropTargetsMeasure(): DropTargetsMeasure {
  let measure = () => {};
  return {
    run: () => measure(),
    use: (next) => {
      measure = next;
    },
  };
}

const DropTargetsMeasureContext = createContext<DropTargetsMeasure>(
  createDropTargetsMeasure()
);

interface ChatDragProviderProps {
  value: ChatDragState;
  /** The drop target under the dragged chat, from `useChatDrag`. */
  overId: string | null;
  children: ReactNode;
}

export function ChatDragProvider({
  value,
  overId,
  children,
}: ChatDragProviderProps) {
  const [measure] = useState(createDropTargetsMeasure);
  return (
    <ChatDragContext.Provider value={value}>
      <ChatDragOverContext.Provider value={overId}>
        <DropTargetsMeasureContext.Provider value={measure}>
          {children}
        </DropTargetsMeasureContext.Provider>
      </ChatDragOverContext.Provider>
    </ChatDragContext.Provider>
  );
}

/**
 * Gives `useRemeasureDropTargets` the `DndContext`'s measure function. Render
 * it one time inside the `DndContext`: it is the one component that reads
 * dnd-kit's context on each pointer move, and it renders nothing.
 */
export function ChatDropTargetsMeasure() {
  const { droppableContainers, measureDroppableContainers } = useDndContext();
  const measure = useContext(DropTargetsMeasureContext);
  useLayoutEffect(() => {
    measure.use(() =>
      measureDroppableContainers([...droppableContainers.keys()])
    );
  });
  return null;
}

/** The chat drag and the pending moves the sidebar shows. */
export function useChatDragState(): ChatDragState {
  return useContext(ChatDragContext);
}

/** Whether a dropped chat waits for the server to move it. Such a row cannot
 *  be dragged: the server's lists do not have it where it shows. */
export function useChatMovePending(chatId: string): boolean {
  const { moves } = useContext(ChatDragContext);
  return moves.some((move) => move.chat.id === chatId);
}

/**
 * A list's chats as the drag and the pending moves show them: a moved chat
 * shows in the list it moves to, and the dragged chat leaves the list it came
 * from while it is over another, and joins the one it is over at its place by
 * recency. The lists order chats by recency, so that place is where it lands;
 * sortable opens the gap under the pointer meanwhile.
 */
export function useShownChats(
  listId: string,
  chats: ChatSession[]
): ChatSession[] {
  const { drag, moves } = useContext(ChatDragContext);
  return useMemo(() => {
    let shown = chats;
    for (const move of moves) {
      shown = placeChat(shown, listId, move.chat, move.to);
    }
    if (drag) shown = placeChat(shown, listId, drag.chat, drag.to ?? drag.from);
    return shown;
  }, [drag, moves, listId, chats]);
}

/** Whether the dragged chat is over this list, which then shows a fill. The
 *  same for every list, Recents and each project alike: the list the chat came
 *  from too. */
export function useChatListHighlighted(listId: string): boolean {
  const { drag } = useContext(ChatDragContext);
  return drag !== null && drag.to === listId;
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
  const { drag } = useContext(ChatDragContext);
  const shown = useShownChats(listId, chats);
  // The sortable ids, kept while the chats stay: `useSortable` compares them
  // by reference, and a new array turns every row's transition off, so the
  // rows would jump instead of sliding.
  const ids = useMemo(() => shown.map((chat) => chatDragId(chat.id)), [shown]);

  // The dragged chat's last place in this list, and the slot it leaves there.
  // Its place is where it shows: sortable opens the gap at the row under the
  // pointer, else at the chat's own row. Leaving from there, the rows keep
  // their places as the slot shrinks.
  const overId = useContext(ChatDragOverContext);
  const dragChatId = drag?.chat.id ?? null;
  const ownIndex =
    dragChatId === null ? -1 : shown.findIndex((c) => c.id === dragChatId);
  const overIndex = overId === null ? -1 : ids.indexOf(overId);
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

/** Re-measures every drop target, for a layout change while the pointer
 *  rests. The function is the same on each render. */
export function useRemeasureDropTargets(): () => void {
  return useContext(DropTargetsMeasureContext).run;
}

/**
 * Re-measures the drop targets on each frame of a height animation and once
 * at its end. A row growing in or a slot shrinking moves the rows below while
 * the pointer can rest, and sortable would otherwise place the gap from the
 * places they had before. Returns a stop for the effect's cleanup.
 */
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
 *
 * A dragged project sees only the project rows, and a dragged chat sees none
 * of them as rows: each project is also its chat list's drop target.
 */
export const chatCollisionDetection: CollisionDetection = (args) => {
  if (projectIdOfOrderDrag(args.active.id) !== null) {
    return closestCenter({
      ...args,
      droppableContainers: args.droppableContainers.filter(
        (container) => projectIdOfOrderDrag(container.id) !== null
      ),
    });
  }
  const hits = pointerWithin(args).filter(
    (hit) => projectIdOfOrderDrag(hit.id) === null
  );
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
  const [drag, setDrag] = useState<ChatDrag | null>(null);
  const [moves, setMoves] = useState<ChatMove[]>([]);
  const nextMoveId = useRef(0);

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
      if (projectIdOfOrderDrag(event.active.id) !== null) return;
      const from = listOf(event.active);
      if (from === null) return;
      const chat = chatsOf(from).find(
        (candidate) => chatDragId(candidate.id) === event.active.id
      );
      if (!chat) return;
      setDrag({ chat, from, to: null });
    },
    [chatsOf]
  );

  const [overId, setOverId] = useState<string | null>(null);
  const onDragOver = useCallback((event: DragOverEvent) => {
    const to = listOf(event.over);
    setOverId(event.over ? String(event.over.id) : null);
    setDrag((current) =>
      current && current.to !== to ? { ...current, to } : current
    );
  }, []);

  /** Ends the drag. Returns the chat, where it came from and the list it was
   *  let go over. */
  const takeDrop = useCallback(
    (event: DragEndEvent) => {
      if (!drag) return null;
      setDrag(null);
      setOverId(null);
      return { chat: drag.chat, from: drag.from, to: listOf(event.over) };
    },
    [drag]
  );

  /** Shows a dropped chat in the list it moves to until the server's lists
   *  catch up. Returns the move's id for `endMove`. */
  const startMove = useCallback(
    (chat: ChatSession, from: string, to: string): number => {
      const id = ++nextMoveId.current;
      setMoves((current) => [
        ...current.filter((move) => move.chat.id !== chat.id),
        { id, chat, from, to, until: Date.now() + SETTLE_TTL_MS },
      ]);
      return id;
    },
    []
  );

  /** Puts a moved chat back where the server's lists have it. */
  const endMove = useCallback((id: number) => {
    setMoves((current) => current.filter((move) => move.id !== id));
  }, []);

  const cancel = useCallback(() => {
    setDrag(null);
    setOverId(null);
  }, []);

  // A dropped chat shows in its new list until the server's lists show it
  // there and not where it was, or until its wait runs out.
  useEffect(() => {
    if (moves.length === 0) return;
    const prune = (now: number) => {
      const keep = (move: ChatMove) =>
        move.until > now &&
        !(
          chatsOf(move.to).some((c) => c.id === move.chat.id) &&
          !chatsOf(move.from).some((c) => c.id === move.chat.id)
        );
      setMoves((current) =>
        current.every(keep) ? current : current.filter(keep)
      );
    };
    prune(Date.now());
    const next = Math.min(...moves.map((move) => move.until));
    const timer = setTimeout(
      () => prune(Math.max(next, Date.now())),
      Math.max(0, next - Date.now())
    );
    return () => clearTimeout(timer);
  }, [moves, chatsOf]);

  const state = useMemo(() => ({ drag, moves }), [drag, moves]);

  return {
    state,
    overId,
    onDragStart,
    onDragOver,
    takeDrop,
    startMove,
    endMove,
    cancel,
  };
}
