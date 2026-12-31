"use client";

import React, {
  useState,
  memo,
  useMemo,
  useEffect,
  useLayoutEffect,
  useRef,
} from "react";
import { useLocale, useTranslations } from "next-intl";
import { useSortable } from "@dnd-kit/sortable";
import { CSS } from "@dnd-kit/utilities";
import {
  CHAT_SLOT_MS,
  chatDragId,
  remeasureDuring,
  useChatDragState,
  useChatMovePending,
  useRemeasureDropTargets,
} from "@/lib/sidebar/chatDrag";
import useChatSessions from "@/hooks/useChatSessions";
import { deleteChatSession, renameChatSession } from "@/app/app/services/lib";
import { ChatSession } from "@/app/app/types";
import { ConfirmationModalLayout, Section } from "@opal/layouts";
import { noProp } from "@/lib/utils";
import { cn } from "@opal/utils";
import {
  Dropdown,
  type DropdownMenuItem,
  type DropdownView,
  Hoverable,
} from "@opal/components";
import { isFixtureId } from "@/lib/dev/fixtureIds";
import type { Project } from "@/lib/projects/types";
import {
  removeChatSessionFromProject,
  createProject as createProjectService,
} from "@/lib/projects/svc";
import { useProjectsContext } from "@/lib/projects/providers";
import { MoveCustomAgentChatModal } from "@/lib/agents/components";
import { UNNAMED_CHAT } from "@/lib/constants";
import ShareChatSessionModal from "@/sections/modals/ShareChatSessionModal";
import { Button, SidebarTab, Text, useCreateModal } from "@opal/components";
import { DRAG_TYPES, LOCAL_STORAGE_KEYS } from "@/lib/sidebar/constants";
import {
  shouldShowMoveModal,
  showErrorNotification,
} from "@/lib/sidebar/utils";
import { handleMoveOperation } from "@/lib/sidebar/svc";
import ButtonRenaming from "@/refresh-components/buttons/ButtonRenaming";
import { useAppPosition } from "@/lib/navigation/hooks";
import { ShownOnly, useKeptPageShown } from "@opal/navigation";
import {
  SvgAlertCircle,
  SvgHandStop,
  SvgCheck,
  SvgChevronLeft,
  SvgBubbleQuestion,
  SvgEdit,
  SvgFolder,
  SvgFolderIn,
  SvgFolderPlus,
  SvgMail,
  SvgMoreHorizontal,
  SvgPin,
  SvgPinned,
  SvgRefreshCw,
  SvgShare,
  SvgTrash,
} from "@opal/icons";
import useOnMount from "@/hooks/useOnMount";
import { markRecentChatShortcutTarget } from "@/lib/shortcuts/utils";
import { usePinChatAgent } from "@/lib/agents/hooks";
import { useChatExportMenu, useChatRunStatus } from "@/lib/chat/hooks";
import { useUnseenRuns, type ChatRunStatus } from "@/lib/chat/runStatus";
import type { IconFunctionComponent } from "@opal/types";
import { prefetchChatPage } from "@/lib/chat/prefetch";
import UnseenMarker from "@/refresh-components/UnseenMarker";

// A pointer that crosses the list does not rest on a row this long, so it
// requests no chat.
const PREFETCH_HOVER_MS = 80;

const RUN_STATUS_ICONS = {
  approval: { icon: SvgHandStop, className: "stroke-theme-amber-05" },
  question: { icon: SvgBubbleQuestion, className: "stroke-theme-amber-05" },
  failed: { icon: SvgAlertCircle, className: "stroke-status-error-05" },
} satisfies Record<
  Exclude<ChatRunStatus, "working" | "done">,
  { icon: IconFunctionComponent; className: string }
>;

/** The mark at the row's end for a status the user should see; none while
 * working, as the title shimmers then. */
function renderRunStatusMarker(
  status: ChatRunStatus,
  label: string
): React.ReactNode {
  if (status === "working") return null;
  if (status === "done")
    return <UnseenMarker label={label} className="me-1.5 block" />;
  const { icon: Icon, className } = RUN_STATUS_ICONS[status];
  return (
    <Icon
      size={16}
      role="img"
      aria-label={label}
      className={cn("me-0.5 shrink-0", className)}
    />
  );
}

interface SortableChatRowProps {
  chatSession: ChatSession;
  projectId: number | undefined;
  disabled: boolean;
  children: React.ReactNode;
}

/**
 * A chat's sortable row in its list's `SortableContext`: while a chat is
 * dragged over the list, the rows slide aside to open a gap under the pointer.
 * The row itself stays in its slot, hidden; the sidebar's drag overlay draws
 * the copy that follows the pointer.
 *
 * It is apart from `ChatButton` because every sortable row renders each time
 * the dragged chat crosses a row. This wrapper is all that renders then: its
 * `children` are the same element, so React skips the chat's own tree.
 */
function SortableChatRow({
  chatSession,
  projectId,
  disabled,
  children,
}: SortableChatRowProps) {
  const mounted = useOnMount();
  // `attributes` is intentionally dropped: it turns the wrapper into a
  // focusable role="button", which adds a second tab stop per row and lets
  // Enter/Space start a keyboard drag that looks like the chat is disabled.
  const { listeners, setNodeRef, isDragging, transform, transition } =
    useSortable({
      id: chatDragId(chatSession.id),
      data: { type: DRAG_TYPES.CHAT, chatSession, projectId },
      disabled,
    });

  // A row that mounts while dragged is the dragged chat joining this list:
  // it grows in from no height, so the rows below move down instead of
  // jumping. It is hidden then, so only its height shows.
  const rowRef = useRef<HTMLDivElement | null>(null);
  const remeasure = useRemeasureDropTargets();
  const joinedWhileDragged = useRef(isDragging);
  useLayoutEffect(() => {
    const row = rowRef.current;
    if (!joinedWhileDragged.current || !row) return;
    const height = row.offsetHeight;
    // oxlint-disable-next-line react-doctor/no-layout-property-animation -- the rows below must move with the slot, as with an accordion
    const grow = row.animate([{ height: "0px" }, { height: `${height}px` }], {
      duration: CHAT_SLOT_MS,
      easing: "ease",
    });
    const stop = remeasureDuring(grow, remeasure);
    // A re-run (React runs effects twice in development) must measure the
    // row's own height, not one this animation holds.
    return () => {
      stop();
      grow.cancel();
    };
  }, [remeasure]);

  return (
    <div
      ref={(node) => {
        setNodeRef(node);
        rowRef.current = node;
      }}
      style={{
        transform: CSS.Translate.toString(transform),
        transition,
        // Hidden while dragged: its slot is the gap, and the overlay copy is
        // the chat then.
        opacity: isDragging ? 0 : 1,
      }}
      {...(mounted ? listeners : {})}
    >
      {children}
    </div>
  );
}

export interface ChatButtonProps {
  chatSession: ChatSession;
  project?: Project;
  /** The indent of a project's chat. The Pinned section shows such a chat
   *  without it. */
  nested?: boolean;
  /** The row's icon, for a section that mixes chats with other rows. */
  icon?: IconFunctionComponent;
  draggable?: boolean;
  jumpShortcut?: { label: string; width: string };
  /** The copy that follows the pointer in a drag: it keeps the hover fill,
   *  as the pointer can leave it while the sidebar clamps it. */
  dragPreview?: boolean;
}

const ChatButton = memo(
  ({
    chatSession,
    project,
    nested = !!project,
    icon,
    draggable = false,
    jumpShortcut,
    dragPreview = false,
  }: ChatButtonProps) => {
    const t = useTranslations("sidebar");
    const appPosition = useAppPosition();
    const active = useMemo(
      () => appPosition.isChat() && appPosition.chat() === chatSession.id,
      [appPosition, chatSession.id]
    );
    const mounted = useOnMount();
    const runStatus = useChatRunStatus(chatSession.id);
    const [displayName, setDisplayName] = useState(
      chatSession.name || UNNAMED_CHAT
    );
    const [renaming, setRenaming] = useState(false);
    const [regeneratingTitle, setRegeneratingTitle] = useState(false);
    const [contextPoint, setContextPoint] = useState<{
      x: number;
      y: number;
    } | null>(null);
    const deleteModal = useCreateModal();
    const shareModal = useCreateModal();
    const [searchTerm, setSearchTerm] = useState("");
    const {
      refreshChatSessions,
      removeSession,
      pinnedChatSessions,
      setChatSessionPinned,
    } = useChatSessions();
    const pinned = pinnedChatSessions.some(
      (pinnedChat) => pinnedChat.id === chatSession.id
    );
    const {
      refreshCurrentProjectDetails,
      projects,
      fetchProjects,
      currentProjectId,
      createProject,
    } = useProjectsContext();
    const example = isFixtureId(chatSession.id);
    const pinChatAgent = usePinChatAgent();
    const { exportMenuItem } = useChatExportMenu(chatSession);
    const markUnseen = useUnseenRuns((state) => state.markUnseen);
    const markSeen = useUnseenRuns((state) => state.markSeen);
    const [menuOpen, setMenuOpen] = useState(false);
    const shown = useKeptPageShown();
    const optionsRef = useRef<HTMLDivElement>(null);
    const prefetchTimer = useRef<number | undefined>(undefined);
    useEffect(() => () => window.clearTimeout(prefetchTimer.current), []);
    const focusOptionsOnOpen = useRef(false);

    // The menu's keys are handled on its trigger, so a menu opened from the
    // row needs focus there.
    useEffect(() => {
      if (!menuOpen) {
        focusOptionsOnOpen.current = false;
        return;
      }
      if (!focusOptionsOnOpen.current) return;
      focusOptionsOnOpen.current = false;
      optionsRef.current?.querySelector("button")?.focus();
    }, [menuOpen]);
    const [optionsFocused, setOptionsFocused] = useState(false);
    const [pendingMoveProjectId, setPendingMoveProjectId] = useState<
      number | null
    >(null);
    const moveCustomAgentModal = useCreateModal();
    const [navigateAfterMoveProjectId, setNavigateAfterMoveProjectId] =
      useState<number | null>(null);

    // The row is dragged from `SortableChatRow`, below. While it is dragged it
    // is no link, so the drop does not open the chat.
    const movePending = useChatMovePending(chatSession.id);
    const { drag } = useChatDragState();
    const isDragging = draggable && drag?.chat.id === chatSession.id;

    // Sync local name state when chatSession.name changes (e.g., after auto-naming)
    useEffect(() => {
      const newName = chatSession.name || UNNAMED_CHAT;
      const oldName = displayName;

      // Only animate if transitioning from UNNAMED_CHAT to a real name
      if (oldName === UNNAMED_CHAT && newName !== UNNAMED_CHAT && mounted) {
        let currentIndex = 0;
        const typingInterval = setInterval(() => {
          currentIndex++;
          setDisplayName(newName.slice(0, currentIndex));

          if (currentIndex >= newName.length) {
            clearInterval(typingInterval);
          }
        }, 30);

        return () => clearInterval(typingInterval);
      } else {
        setDisplayName(newName);
      }
    }, [chatSession.name, mounted]);

    const filteredProjects = useMemo(() => {
      const term = searchTerm.trim().toLowerCase();
      if (!term) return projects;
      return projects.filter((project) =>
        project.name.toLowerCase().includes(term)
      );
    }, [projects, searchTerm]);

    const availableProjects = filteredProjects.filter(
      (candidateProject) => candidateProject.id !== project?.id
    );
    // The move page: the view's own search filters the projects; the way
    // back and the create row stay pinned above the filter.
    const moveView: DropdownView = {
      search: {
        placeholder: t("chatButton.projectSearchInput.placeholder"),
        onChange: setSearchTerm,
      },
      items: [
        {
          kind: "action",
          id: "back",
          pinned: true,
          icon: SvgChevronLeft,
          title: t("chatButton.moveToProject.label"),
          onSelect: (views) => views.pop(),
        },
        ...projects
          .filter((candidateProject) => candidateProject.id !== project?.id)
          .map(
            (targetProject): DropdownMenuItem => ({
              kind: "action",
              id: `project-${targetProject.id}`,
              icon: SvgFolder,
              title: targetProject.name,
              onSelect: () => handleChatMove(targetProject),
            })
          ),
        // A create row when no project matches the search.
        ...(availableProjects.length === 0 && searchTerm.trim() !== ""
          ? [
              {
                kind: "group" as const,
                items: [
                  {
                    kind: "action" as const,
                    id: "create-new",
                    pinned: true,
                    icon: SvgFolderPlus,
                    title: t("chatButton.createProject.label", {
                      projectName: searchTerm.trim(),
                    }),
                    onSelect: () =>
                      handleCreateProjectAndMove(searchTerm.trim()),
                  },
                ],
              },
            ]
          : []),
      ],
    };
    const unread = runStatus === "done" || runStatus === "failed";
    const canToggleUnread = runStatus === null || unread;
    const menuItems: DropdownMenuItem[] = [
      {
        kind: "action",
        id: "pin",
        icon: pinned ? SvgPinned : SvgPin,
        title: pinned ? t("chatButton.unpin.label") : t("chatButton.pin.label"),
        onSelect: () => void handlePinToggle(),
      },
      {
        kind: "action",
        id: "share",
        icon: SvgShare,
        title: t("chatButton.share.label"),
        onSelect: () => shareModal.toggle(true),
      },
      {
        kind: "action",
        id: "rename",
        icon: SvgEdit,
        title: t("chatButton.rename.label"),
        onSelect: () => setRenaming(true),
      },
      {
        kind: "action",
        id: "regenerate-title",
        icon: SvgRefreshCw,
        title: t("chatButton.regenerateTitle.label"),
        disabled: regeneratingTitle,
        onSelect: () => void handleRegenerateTitle(),
      },
      ...(canToggleUnread
        ? [
            {
              kind: "action" as const,
              id: "toggle-unread",
              icon: unread ? SvgCheck : SvgMail,
              title: unread
                ? t("chatButton.markRead.label")
                : t("chatButton.markUnread.label"),
              onSelect: () =>
                unread
                  ? markSeen(chatSession.id)
                  : markUnseen(chatSession.id, "done"),
            },
          ]
        : []),
      {
        kind: "action",
        id: "move",
        icon: SvgFolderIn,
        title: t("chatButton.moveToProject.label"),
        // A pending move shows the chat where the server does not have it
        // yet: an action on its membership would conflict with that move.
        disabled: movePending,
        onSelect: (views) => views.push("move"),
      },
      exportMenuItem,
      ...(project
        ? [
            {
              kind: "action" as const,
              id: "remove",
              icon: SvgFolder,
              title: t("chatButton.removeFromProject.label", {
                projectName: project.name,
              }),
              disabled: movePending,
              onSelect: () => handleRemoveFromProject(),
            },
          ]
        : []),
      {
        kind: "group",
        items: [
          {
            kind: "action",
            id: "delete",
            icon: SvgTrash,
            danger: true,
            title: t("chatButton.delete.label"),
            disabled: movePending,
            onSelect: () => deleteModal.toggle(true),
          },
        ],
      },
    ];

    // Pin the chat's agent when clicking on the conversation
    const chatLink = appPosition.linkToChat(chatSession.id);

    async function handleClick(event: React.MouseEvent<HTMLElement>) {
      chatLink.onClick(event);
      await pinChatAgent(chatSession);
    }

    // A project's chat rows read the projects cache, not the recents list.
    async function refreshAfterRename() {
      await Promise.all([
        refreshChatSessions(),
        project ? fetchProjects() : undefined,
        project && currentProjectId
          ? refreshCurrentProjectDetails()
          : undefined,
      ]);
    }

    async function handleRename(newName: string) {
      setDisplayName(newName);
      await renameChatSession(chatSession.id, newName);
      await refreshAfterRename();
    }

    async function handleRegenerateTitle() {
      setRegeneratingTitle(true);
      try {
        const response = await renameChatSession(chatSession.id, null, true);
        if (!response.ok) throw new Error(`Rename failed: ${response.status}`);
        await refreshAfterRename();
      } catch (error) {
        console.error("Failed to regenerate chat title:", error);
        showErrorNotification(t("chatButton.regenerateTitleError.message"));
      } finally {
        setRegeneratingTitle(false);
      }
    }

    async function handlePinToggle() {
      try {
        await setChatSessionPinned(chatSession, !pinned);
      } catch (error) {
        console.error("Failed to change the chat's pin:", error);
        showErrorNotification(
          pinned
            ? t("chatButton.unpinError.message")
            : t("chatButton.pinError.message")
        );
      }
    }

    function handleContextMenu(event: React.MouseEvent<HTMLElement>) {
      if (renaming || event.target instanceof HTMLInputElement) return;
      event.preventDefault();
      setContextPoint({ x: event.clientX, y: event.clientY });
      setMenuOpen(true);
      focusOptionsOnOpen.current = true;
    }

    function handleDoubleClick(event: React.MouseEvent<HTMLElement>) {
      if (
        renaming ||
        event.metaKey ||
        event.ctrlKey ||
        event.shiftKey ||
        event.altKey ||
        (event.target instanceof Element &&
          event.target.closest('[data-testid="ChatButton/options"]'))
      )
        return;
      event.preventDefault();
      // The first click opens the chat, which focuses the composer on load
      // and would blur the rename input.
      markRecentChatShortcutTarget(chatSession.id);
      setRenaming(true);
    }

    async function handleChatDelete() {
      try {
        await deleteChatSession(chatSession.id);
        removeSession(chatSession.id);

        // Never leave the user on the chat they deleted.
        if (active) {
          if (project) {
            appPosition.openProject(project.id, { replace: true });
          } else {
            appPosition.openNewSession({ replace: true });
          }
        }

        if (project) {
          await fetchProjects();
          await refreshCurrentProjectDetails();
        }
        await refreshChatSessions();
      } catch (error) {
        console.error("Failed to delete chat:", error);
        showErrorNotification(t("chatButton.deleteError.message"));
      }
    }

    async function performMove(targetProjectId: number) {
      try {
        await handleMoveOperation({
          chatSession,
          targetProjectId,
          refreshChatSessions,
          refreshCurrentProjectDetails,
          fetchProjects,
          currentProjectId,
        });
        setSearchTerm("");
      } catch (error) {
        console.error("Failed to move chat:", error);
      }
    }

    async function handleChatMove(targetProject: Project) {
      if (shouldShowMoveModal(chatSession)) {
        setPendingMoveProjectId(targetProject.id);
        moveCustomAgentModal.toggle(true);
        return;
      }
      await performMove(targetProject.id);
    }

    async function handleRemoveFromProject() {
      try {
        await removeChatSessionFromProject(chatSession.id);
        const projectRefreshPromise = currentProjectId
          ? refreshCurrentProjectDetails()
          : fetchProjects();
        await Promise.all([refreshChatSessions(), projectRefreshPromise]);
        setSearchTerm("");
      } catch (error) {
        console.error("Failed to remove chat from project:", error);
      }
    }

    async function handleCreateProjectAndMove(projectName: string) {
      try {
        // Create the new project using the service directly (without navigation)
        const newProject = await createProjectService(projectName);

        await fetchProjects();

        // Mark that we want to navigate to this project after moving
        setNavigateAfterMoveProjectId(newProject.id);

        if (shouldShowMoveModal(chatSession)) {
          setPendingMoveProjectId(newProject.id);
          moveCustomAgentModal.toggle(true);
          setSearchTerm("");
          return;
        }

        await performMove(newProject.id);

        appPosition.openProject(newProject.id);
        setNavigateAfterMoveProjectId(null);
      } catch (error) {
        console.error("Failed to create project and move chat:", error);
        showErrorNotification(t("chatButton.createProjectError.message"));
        setNavigateAfterMoveProjectId(null);
      }
    }

    const runStatusLabel = runStatus
      ? t(`chatButton.runStatus.${runStatus}.label`)
      : undefined;
    const runStatusMarker =
      runStatus && runStatusLabel
        ? renderRunStatusMarker(runStatus, runStatusLabel)
        : null;
    // A row shows no time, only its run state.
    const restingMarker = runStatusMarker;
    const optionsButton = (
      <Dropdown.Trigger asChild>
        <Button
          icon={SvgMoreHorizontal}
          prominence="internal"
          size="sm"
          interaction={menuOpen ? "hover" : "rest"}
          aria-label={t("chatButton.options.label")}
          onFocus={() => setOptionsFocused(true)}
          onBlur={() => setOptionsFocused(false)}
        />
      </Dropdown.Trigger>
    );

    const rightMenu = example ? (
      restingMarker
    ) : (
      <>
        <div
          role="presentation"
          ref={optionsRef}
          data-testid="ChatButton/options"
          onClick={noProp()}
        >
          {!renaming && runStatusMarker && (
            <span
              data-touch-run-marker
              className="pointer-events-none hidden no-hover:block absolute end-6 top-1/2 -translate-y-1/2"
            >
              {runStatusMarker}
            </span>
          )}
          {(!renaming || menuOpen) &&
            (restingMarker ? (
              <Hoverable.Item
                group="ChatButton"
                variant="replace-on-hover"
                resting={restingMarker}
              >
                {optionsButton}
              </Hoverable.Item>
            ) : (
              <Hoverable.Item group="ChatButton">
                {optionsButton}
              </Hoverable.Item>
            ))}
        </div>
        <Dropdown.Data
          label={t("chatButton.options.label")}
          // The default 15rem cap hides "Delete" below a scroll.
          maxHeight="none"
          items={menuItems}
          views={{ move: moveView }}
        />
      </>
    );

    const jumpHint =
      jumpShortcut && !renaming && !menuOpen && !optionsFocused ? (
        <span dir="ltr" aria-hidden="true" className="pointer-events-none!">
          <Text
            font="figure-keystroke"
            color="text-03"
            wordWrap="whitespace-nowrap"
          >
            {jumpShortcut.label}
          </Text>
        </span>
      ) : null;

    const popover = (
      <Dropdown
        width={60}
        side="right"
        open={menuOpen && shown}
        virtualAnchor={
          contextPoint
            ? {
                getBoundingClientRect: () =>
                  new DOMRect(contextPoint.x, contextPoint.y, 0, 0),
              }
            : undefined
        }
        onOpenChange={(open) => {
          setMenuOpen(open);
          if (!open) setContextPoint(null);
        }}
      >
        <Hoverable.Root
          group="ChatButton"
          data-testid="ChatButton"
          onContextMenu={example ? undefined : handleContextMenu}
          onDoubleClick={example ? undefined : handleDoubleClick}
          onPointerEnter={() => {
            if (active || renaming) return;
            prefetchTimer.current = window.setTimeout(
              () => prefetchChatPage(chatSession.id),
              PREFETCH_HOVER_MS
            );
          }}
          onPointerLeave={() => window.clearTimeout(prefetchTimer.current)}
          onPointerDown={(event) => {
            window.clearTimeout(prefetchTimer.current);
            if (event.button === 0 && !active && !renaming) {
              prefetchChatPage(chatSession.id);
            }
          }}
          interaction={menuOpen ? "hover" : "rest"}
        >
          <SidebarTab
            icon={icon}
            href={isDragging || renaming ? undefined : chatLink.href}
            onClick={renaming ? undefined : handleClick}
            selected={active}
            interaction={renaming || dragPreview ? "hover" : undefined}
            loading={runStatus === "working" || regeneratingTitle}
            // While renaming, no menu: the title keeps its room on hover.
            rightChildren={renaming ? undefined : (jumpHint ?? rightMenu)}
            rightChildrenAtRest={
              (jumpHint && jumpShortcut?.width) ||
              // The 16px marker and 4px before it
              (!renaming && !!runStatusMarker && "1.25rem")
            }
            nested={nested}
            labelEditor={
              renaming && (
                <ButtonRenaming
                  initialName={chatSession.name}
                  onRename={handleRename}
                  onClose={() => setRenaming(false)}
                />
              )
            }
          >
            {displayName}
          </SidebarTab>
        </Hoverable.Root>
      </Dropdown>
    );

    return (
      <>
        <ShownOnly>
          <deleteModal.Provider>
            <ConfirmationModalLayout
              title={t("chatButton.deleteConfirmation.title")}
              icon={SvgTrash}
              onClose={() => deleteModal.toggle(false)}
              submit={
                <Button
                  variant="danger"
                  onClick={() => {
                    deleteModal.toggle(false);
                    handleChatDelete();
                  }}
                >
                  {t("chatButton.deleteConfirmation.confirmButton.label")}
                </Button>
              }
            >
              {t("chatButton.deleteConfirmation.description")}
            </ConfirmationModalLayout>
          </deleteModal.Provider>

          <moveCustomAgentModal.Provider>
            <MoveCustomAgentChatModal
              onCancel={() => {
                moveCustomAgentModal.toggle(false);
                setPendingMoveProjectId(null);
                setNavigateAfterMoveProjectId(null);
              }}
              onConfirm={async (doNotShowAgain: boolean) => {
                if (doNotShowAgain && typeof window !== "undefined") {
                  window.localStorage.setItem(
                    LOCAL_STORAGE_KEYS.HIDE_MOVE_CUSTOM_AGENT_MODAL,
                    "true"
                  );
                }
                const target = pendingMoveProjectId;
                const shouldNavigate = navigateAfterMoveProjectId;
                moveCustomAgentModal.toggle(false);
                setPendingMoveProjectId(null);
                if (target != null) {
                  await performMove(target);
                  if (shouldNavigate != null) {
                    appPosition.openProject(shouldNavigate);
                    setNavigateAfterMoveProjectId(null);
                  }
                }
              }}
            />
          </moveCustomAgentModal.Provider>

          <shareModal.Provider>
            <ShareChatSessionModal
              chatSession={chatSession}
              onClose={() => shareModal.toggle(false)}
            />
          </shareModal.Provider>
        </ShownOnly>

        {draggable ? (
          <SortableChatRow
            chatSession={chatSession}
            projectId={project?.id}
            disabled={renaming || movePending}
          >
            {popover}
          </SortableChatRow>
        ) : (
          popover
        )}
      </>
    );
  }
);
ChatButton.displayName = "ChatButton";

export default ChatButton;
