"use client";

import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { useTranslations } from "next-intl";
import { ShownOnly, useKeptPageShown } from "@opal/navigation";
import { useDroppable } from "@dnd-kit/core";
import { isFixtureId } from "@/lib/dev/fixtureIds";
import { SortableContext, useSortable } from "@dnd-kit/sortable";
import { CSS } from "@dnd-kit/utilities";
import {
  chatListId,
  chatListSortingStrategy,
  projectOrderDragId,
  useChatDragState,
  useChatList,
  withLeavingSlot,
  useChatListHighlighted,
} from "@/lib/sidebar/chatDrag";
import {
  Button,
  Dropdown,
  Fold,
  SidebarTab,
  useCreateModal,
  type DropdownMenuItem,
} from "@opal/components";
import { ConfirmationModalLayout } from "@opal/layouts";
import { cn, prefersReducedMotion } from "@opal/utils";
import { Hoverable } from "@opal/core";
import {
  SvgEdit,
  SvgFolder,
  SvgFolderOpen,
  SvgFolderPartialOpen,
  SvgMoreHorizontal,
  SvgTrash,
} from "@opal/icons";
import ChatButton from "@/sections/sidebar/ChatButton";
import { useShownAppPosition } from "@/lib/navigation/hooks";
import { noProp } from "@/lib/utils";
import { DRAG_TYPES } from "@/lib/sidebar/constants";
import { useActiveProject } from "@/lib/projects/hooks";
import type { Project } from "@/lib/projects/types";
import { useProjectsContext } from "@/lib/projects/providers";
import ButtonRenaming from "@/refresh-components/buttons/ButtonRenaming";

/**
 * What the folder glyph needs from the row it sits in.
 *
 * It arrives by context rather than as props because `SidebarTab` renders
 * `icon` as a component type and passes it nothing of ours.
 */
interface FolderIconState {
  open: boolean;
  onToggle: () => void;
}
const FolderIconContext = createContext<FolderIconState | null>(null);

/**
 * The folder glyph for a project row: open or closed by fold state, previewing
 * the partial-open folder on hover, and toggling the fold on click without
 * letting the click reach the row underneath.
 *
 * After a click the preview stays off until the pointer leaves, so the icon does
 * not preview the state the user just left.
 *
 * Declared once, at module scope, and that is the point. `SidebarTab` renders
 * `icon` as a component type, so handing it a fresh function each render would
 * be handing it a new type: React tears the button down and builds another,
 * losing keyboard focus the moment you press it and dropping the hover preview
 * on any unrelated re-render. Hover state lives here, where it re-renders
 * without changing type, and the fold state comes through the context.
 */
export function FolderIcon() {
  const t = useTranslations("chat");
  const state = useContext(FolderIconContext);
  const [hovering, setHovering] = useState(false);
  const [previewEnabled, setPreviewEnabled] = useState(true);

  if (!state) return null;
  const { open, onToggle } = state;

  const Glyph =
    hovering && previewEnabled
      ? SvgFolderPartialOpen
      : open
        ? SvgFolderOpen
        : SvgFolder;

  return (
    <button
      type="button"
      data-testid="ProjectFolderIcon"
      // The glyph carries no text, so the control needs its own name and state.
      aria-label={
        open
          ? t("projects.folder.collapse.ariaLabel")
          : t("projects.folder.expand.ariaLabel")
      }
      aria-expanded={open}
      className="relative z-100 p-0 cursor-pointer"
      onMouseEnter={() => setHovering(true)}
      onMouseLeave={() => {
        setHovering(false);
        setPreviewEnabled(true);
      }}
      onClick={noProp(() => {
        setPreviewEnabled(false);
        onToggle();
      })}
    >
      <Glyph size={16} className="text-text-03" />
    </button>
  );
}

/**
 * Wrap the row whose `SidebarTab` renders {@link FolderIcon}, so the glyph can
 * read the fold state without the icon component changing identity.
 */
export interface FolderIconProviderProps extends FolderIconState {
  children: React.ReactNode;
}
export function FolderIconProvider({
  open,
  onToggle,
  children,
}: FolderIconProviderProps) {
  const value = useMemo(() => ({ open, onToggle }), [open, onToggle]);
  return (
    <FolderIconContext.Provider value={value}>
      {children}
    </FolderIconContext.Provider>
  );
}

/**
 * A project's sidebar row: the folder tab itself plus, when unfolded, the
 * project's chats. Doubles as a drop target for dragging a chat into it.
 */
// Each project's expansion, kept while its row unmounts: switching the rail's
// window away from Chat and back remounts the rows.
const expandedProjects = new Map<number, boolean>();

/** After a drop, the row glides to its place for this long. The new order
 *  can come a render after the drag ends, so the glide follows it. */
const DROP_GLIDE_MS = 200;

/** How long a dragged chat rests over a folded project before it opens:
 *  short, yet long enough that a drag passing over does not open it. */
const DRAG_HOVER_OPEN_MS = 150;

export interface ProjectFolderButtonProps {
  project: Project;
}
export function ProjectFolderButton({ project }: ProjectFolderButtonProps) {
  const t = useTranslations("chat");
  const appPosition = useShownAppPosition();
  const activeProject = useActiveProject();
  const isActiveProject = activeProject?.id === project.id;
  // The project the URL names, else the open chat's.
  const urlProjectId = appPosition.project();
  const isOpenProject =
    urlProjectId !== null ? urlProjectId === project.id : isActiveProject;
  const [open, setOpenState] = useState(
    () => expandedProjects.get(project.id) ?? isActiveProject
  );
  const setOpen = useCallback(
    (next: boolean | ((prev: boolean) => boolean)) =>
      setOpenState((prev) => {
        const value = typeof next === "function" ? next(prev) : next;
        expandedProjects.set(project.id, value);
        return value;
      }),
    [project.id]
  );
  const deleteConfirmationModal = useCreateModal();
  const { renameProject, deleteProject } = useProjectsContext();
  const [isEditing, setIsEditing] = useState(false);
  const [menuOpen, setMenuOpen] = useState(false);
  const shown = useKeptPageShown();

  // Unfold whichever project the user moves into, so its chats are visible on
  // arrival. Only ever opens — folding it again while still inside the project
  // sticks, because the effect does not re-run until the active project changes.
  // A remounted row keeps its saved expansion, even when it is the active
  // project; only becoming active opens it.
  const restoredRef = useRef(expandedProjects.has(project.id));
  useEffect(() => {
    if (restoredRef.current) {
      restoredRef.current = false;
      return;
    }
    if (isActiveProject) setOpen(true);
  }, [isActiveProject, setOpen]);

  const dropId = chatListId(project.id);
  const {
    chats: shownChats,
    ids: shownChatIds,
    leaving: leavingSlot,
  } = useChatList(dropId, project.chat_sessions);
  // A folded project that a dragged chat rests over opens for a look (a
  // peek), and folds again when the chat moves on. The chat's list comes from
  // the drag state: once the project opens, the pointer is over its chats,
  // which are drop targets of their own.
  const { drag, moves } = useChatDragState();
  const dragOverThis = drag !== null && drag.to === dropId;
  const [peek, setPeek] = useState(false);
  useEffect(() => {
    if (!dragOverThis || open) return;
    const timer = setTimeout(() => setPeek(true), DRAG_HOVER_OPEN_MS);
    return () => clearTimeout(timer);
  }, [dragOverThis, open]);
  // Opened once per drop, so the user can fold the project while the move
  // waits for the server.
  const movedIn = moves.findLast((move) => move.to === dropId);
  const [openedForMove, setOpenedForMove] = useState<number | null>(null);
  if (movedIn && movedIn.id !== openedForMove) {
    // A chat moved in by a drop lands here, so the project stays open, also
    // when the drop came before the peek.
    setOpenedForMove(movedIn.id);
    setOpen(true);
    setPeek(false);
  } else if (peek && !dragOverThis) {
    setPeek(false);
  }
  const shownOpen = open || peek;

  const highlighted = useChatListHighlighted(dropId);
  const { setNodeRef } = useDroppable({
    id: dropId,
    data: {
      type: DRAG_TYPES.PROJECT,
      project,
    },
  });
  // The row is also sortable among the projects, under its own id: the user
  // drags it by its tab to a new place. `attributes` is dropped, as on a chat
  // row: it would make the wrapper a second tab stop. Only the pointer starts
  // the drag: the key listener would take Space and Enter from the tab's own
  // buttons.
  const {
    listeners: orderListeners,
    setNodeRef: setOrderNodeRef,
    isDragging,
    transform,
    transition,
  } = useSortable({
    id: projectOrderDragId(project.id),
    data: { type: DRAG_TYPES.PROJECT_ORDER },
    // The menu's rows are in the tab's React tree, so a press on one
    // would start a drag.
    disabled: isFixtureId(project.id) || isEditing || menuOpen,
  });
  const pointerOrderListeners = Object.fromEntries(
    Object.entries(orderListeners ?? {}).filter(
      ([name]) => name !== "onKeyDown"
    )
  );

  // A dragged project is the row itself, with no drag copy, so nothing
  // carries it from where it was let go to its place: the row does.
  const rowRef = useRef<HTMLDivElement | null>(null);
  const draggedTop = useRef<number | null>(null);
  const dropGlide = useRef<{
    from: number;
    until: number;
    animation: Animation | null;
  } | null>(null);
  useLayoutEffect(() => {
    const row = rowRef.current;
    if (!row) return;
    if (isDragging) {
      // A row grabbed again while it glides follows the pointer at once.
      dropGlide.current?.animation?.cancel();
      draggedTop.current = row.getBoundingClientRect().top;
      dropGlide.current = null;
      return;
    }
    const now = performance.now();
    if (draggedTop.current !== null) {
      dropGlide.current = {
        from: draggedTop.current,
        until: now + DROP_GLIDE_MS,
        animation: null,
      };
      draggedTop.current = null;
    }
    const glide = dropGlide.current;
    if (!glide) return;
    if (now > glide.until || prefersReducedMotion()) {
      dropGlide.current = null;
      return;
    }
    // Where the row is drawn now, then where the layout has it.
    const drawn = glide.animation
      ? row.getBoundingClientRect().top
      : glide.from;
    glide.animation?.cancel();
    glide.animation = null;
    const distance = drawn - row.getBoundingClientRect().top;
    if (Math.abs(distance) < 1) return;
    glide.animation = row.animate(
      [
        { transform: `translateY(${distance}px)` },
        { transform: "translateY(0)" },
      ],
      { duration: DROP_GLIDE_MS, easing: "ease-out" }
    );
  });

  function handleTextClick() {
    appPosition.openProject(project.id);
  }

  async function handleRename(newName: string) {
    await renameProject(project.id, newName);
  }

  const menuItems: DropdownMenuItem[] = [
    {
      kind: "action",
      id: "rename-project",
      icon: SvgEdit,
      title: t("projects.folder.rename.label"),
      onSelect: () => setIsEditing(true),
    },
    {
      kind: "group",
      items: [
        {
          kind: "action",
          id: "delete-project",
          icon: SvgTrash,
          danger: true,
          title: t("projects.folder.delete.label"),
          onSelect: () => deleteConfirmationModal.toggle(true),
        },
      ],
    },
  ];

  return (
    <div
      ref={(node) => {
        rowRef.current = node;
        setNodeRef(node);
        setOrderNodeRef(node);
      }}
      style={{
        transform: CSS.Translate.toString(transform),
        transition,
      }}
      className={cn(
        "transition-colors duration-200 rounded-08",
        highlighted && "bg-background-tint-03",
        // The dragged project moves with its chats, above the other rows.
        isDragging && "relative z-10 bg-background-tint-02 shadow-box-01"
      )}
    >
      {/* Confirmation Modal (only for deletion) */}
      <ShownOnly>
        <deleteConfirmationModal.Provider>
          <ConfirmationModalLayout
            title={t("projects.folder.deleteModal.title")}
            icon={SvgTrash}
            onClose={() => deleteConfirmationModal.toggle(false)}
            submit={
              <Button
                variant="danger"
                onClick={() => {
                  deleteConfirmationModal.toggle(false);
                  deleteProject(project.id);
                }}
              >
                {t("projects.folder.deleteModal.confirmButton.label")}
              </Button>
            }
          >
            {t("projects.folder.deleteModal.message")}
          </ConfirmationModalLayout>
        </deleteConfirmationModal.Provider>
      </ShownOnly>

      <FolderIconProvider
        open={shownOpen}
        onToggle={() => setOpen((prev) => !prev)}
      >
        {/* The tab is the handle: a drag from a chat below moves the chat. */}
        <div {...pointerOrderListeners}>
          <Dropdown
            width={60}
            side="right"
            align="end"
            open={menuOpen && shown}
            onOpenChange={setMenuOpen}
          >
            <Dropdown.Anchor asChild>
              <Hoverable.Root
                group="ProjectFolderButton"
                interaction={menuOpen ? "hover" : "rest"}
              >
                <SidebarTab
                  icon={FolderIcon}
                  selected={
                    isOpenProject && (appPosition.isProject() || !shownOpen)
                  }
                  interaction={isEditing ? "hover" : undefined}
                  onClick={isEditing ? undefined : noProp(handleTextClick)}
                  // While renaming, no menu (unless it is still closing): the
                  // title keeps its room on hover.
                  rightChildren={
                    isEditing && !menuOpen ? undefined : (
                      <>
                        <div role="presentation" onClick={noProp()}>
                          {(!isEditing || menuOpen) && (
                            <Hoverable.Item group="ProjectFolderButton">
                              <Dropdown.Trigger asChild>
                                <Button
                                  icon={SvgMoreHorizontal}
                                  prominence="internal"
                                  size="sm"
                                  interaction={menuOpen ? "hover" : "rest"}
                                  aria-label={t(
                                    "projects.folder.options.label"
                                  )}
                                />
                              </Dropdown.Trigger>
                            </Hoverable.Item>
                          )}
                        </div>
                        <Dropdown.Data
                          label={t("projects.folder.options.label")}
                          items={menuItems}
                        />
                      </>
                    )
                  }
                  labelEditor={
                    isEditing && (
                      <ButtonRenaming
                        initialName={project.name}
                        onRename={handleRename}
                        onClose={() => setIsEditing(false)}
                      />
                    )
                  }
                >
                  {project.name}
                </SidebarTab>
              </Hoverable.Root>
            </Dropdown.Anchor>
          </Dropdown>
        </div>
      </FolderIconProvider>

      <Fold open={shownOpen}>
        <SortableContext
          id={dropId}
          items={shownChatIds}
          strategy={chatListSortingStrategy}
        >
          {withLeavingSlot(
            shownChats.map((chatSession) => (
              <ChatButton
                key={chatSession.id}
                chatSession={chatSession}
                project={project}
                draggable
              />
            )),
            leavingSlot
          )}
        </SortableContext>
      </Fold>
    </div>
  );
}
