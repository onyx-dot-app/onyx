"use client";

import {
  CurrentUrl,
  KeptPage,
  useNavigation,
  usePathname,
} from "@opal/navigation";
import {
  useCallback,
  useMemo,
  useState,
  useEffect,
  useLayoutEffect,
  useRef,
} from "react";
import type { Route } from "next";
import { useTranslations } from "next-intl";
import ChatButton from "@/sections/sidebar/ChatButton";
import { useTrackChatRuns } from "@/lib/chat/hooks";
import type { DragEndEvent } from "@dnd-kit/core";
import {
  DndContext,
  DragOverlay,
  MeasuringStrategy,
  KeyboardSensor,
  PointerSensor,
  useSensor,
  useSensors,
} from "@dnd-kit/core";
import {
  arrayMove,
  SortableContext,
  sortableKeyboardCoordinates,
  verticalListSortingStrategy,
} from "@dnd-kit/sortable";
import { createPortal } from "react-dom";
import {
  ChatDragProvider,
  ChatDropTargetsMeasure,
  projectIdOfChatList,
  projectIdOfOrderDrag,
  projectOrderDragId,
  PROJECT_ORDER_LIST_ID,
  useChatDrag,
  chatCollisionDetection,
  chatListSortingStrategy,
  useChatListHighlighted,
  useChatList,
  withLeavingSlot,
} from "@/lib/sidebar/chatDrag";
import { useDroppable } from "@dnd-kit/core";
import {
  restrictToFirstScrollableAncestor,
  restrictToVerticalAxis,
} from "@dnd-kit/modifiers";
import useChatSessions from "@/hooks/useChatSessions";
import { isFixtureId } from "@/lib/dev/fixtureIds";
import { useProjects } from "@/lib/projects/hooks";
import {
  CreateProjectModal,
  ProjectDragPreview,
  ProjectFolderButton,
} from "@/lib/projects/components";
import { MoveCustomAgentChatModal } from "@/lib/agents/components";
import { useProjectsContext } from "@/lib/projects/providers";
import {
  removeChatSessionFromProject,
  setProjectOrder,
} from "@/lib/projects/svc";
import type { Project } from "@/lib/projects/types";
import { SidebarLoader } from "@opal/loaders";
import { SidebarLayouts } from "@opal/layouts";
import BrandedSidebarHeader from "@/sections/sidebar/BrandedSidebarHeader";
import GettingStartedFooter from "@/sections/playground-onboarding/GettingStartedFooter";
import { Text } from "@opal/components";
import { cn, prefersReducedMotion } from "@opal/utils";
import { DRAG_TYPES, LOCAL_STORAGE_KEYS } from "@/lib/sidebar/constants";
import {
  shouldShowMoveModal,
  showErrorNotification,
} from "@/lib/sidebar/utils";
import { handleMoveOperation } from "@/lib/sidebar/svc";
import { SidebarTab } from "@opal/components";
import { ChatSession } from "@/app/app/types";
import { useAppPosition } from "@/lib/navigation/hooks";
import { useOpenedSharedChats } from "@/lib/chat/sharedChat";
import SharedChatButton from "@/sections/sidebar/SharedChatButton";
import { useCreateModal } from "@opal/components";
import { SvgEditBig, SvgFolderPlus, SvgSearchMenu } from "@opal/icons";
import ScheduledTasksSidebarContent from "@/sections/scheduledTasks/ScheduledTasksSidebarContent";
import ChatSearchCommandMenu, {
  ChatSearchTrigger,
} from "@/sections/sidebar/ChatSearchCommandMenu";
import ChatShortcuts, {
  useChatJumpHint,
} from "@/sections/sidebar/ChatShortcuts";
import { JUMP_TO_CHAT_SHORTCUTS } from "@/lib/shortcuts/constants";
import { formatHotkey } from "@/lib/shortcuts/utils";
import { useSidebarWindow, useWindowHomes } from "@/lib/sidebar/hooks";
import AdminSidebarContent from "@/sections/sidebar/AdminSidebarContent";
import AppRail from "@/sections/sidebar/AppRail";
import AgentsSidebarContent from "@/sections/sidebar/AgentsSidebarContent";
import LibrarySidebarContent from "@/sections/library/LibrarySidebarContent";
import CustomizeSidebarContent from "@/sections/customize/CustomizeSidebarContent";
import SettingsSidebarContent from "@/sections/settings/SettingsSidebarContent";
import ReadOnlyCard from "@/sections/playground-trial/ReadOnlyCard";
import { usePlaygroundDeletion } from "@/lib/playground-trial/hooks";

interface RecentsSectionProps {
  chatSessions: ChatSession[];
  isLoading: boolean;
  hasMore: boolean;
  isLoadingMore: boolean;
  onLoadMore: () => void;
}

function RecentsSection({
  chatSessions,
  isLoading,
  hasMore,
  isLoadingMore,
  onLoadMore,
}: RecentsSectionProps) {
  const t = useTranslations("sidebar");
  const {
    chats: shownChats,
    ids: shownChatIds,
    leaving: leavingSlot,
  } = useChatList(DRAG_TYPES.RECENTS, chatSessions);
  const { modifier: jumpHintModifier, isMac } = useChatJumpHint();
  const appPosition = useAppPosition();
  const currentChatId = appPosition.isChat() ? appPosition.chat() : null;
  const keyNames = {
    ctrl: t("chatSearch.keys.ctrl"),
    alt: t("chatSearch.keys.alt"),
    shift: t("chatSearch.keys.shift"),
  };
  const highlighted = useChatListHighlighted(DRAG_TYPES.RECENTS);
  const { setNodeRef } = useDroppable({
    id: DRAG_TYPES.RECENTS,
    data: {
      type: DRAG_TYPES.RECENTS,
    },
  });

  const sentinelRef = useRef<HTMLDivElement | null>(null);
  const onLoadMoreRef = useRef(onLoadMore);

  // Layout effect: an already-scheduled observer callback must not see the
  // previous page's loadMore after commit.
  useLayoutEffect(() => {
    onLoadMoreRef.current = onLoadMore;
  }, [onLoadMore]);

  useEffect(() => {
    if (!hasMore || isLoadingMore) return;

    const sentinel = sentinelRef.current;
    if (!sentinel) return;

    const observer = new IntersectionObserver(
      (entries) => {
        if (entries[0]?.isIntersecting) {
          onLoadMoreRef.current();
        }
      },
      { threshold: 0 }
    );

    observer.observe(sentinel);
    return () => observer.disconnect();
  }, [hasMore, isLoadingMore]);

  return (
    <div
      ref={setNodeRef}
      className={cn(
        "transition-colors duration-200 rounded-08 h-full",
        highlighted && "bg-background-tint-03"
      )}
    >
      <SidebarLayouts.Section title={t("appSidebar.recents.title")}>
        {isLoading ? (
          <SidebarLoader count={5} />
        ) : shownChats.length === 0 ? (
          <div className="px-3">
            <Text as="p" color="text-01">
              {t("appSidebar.recents.empty.text")}
            </Text>
          </div>
        ) : (
          <SortableContext
            id={DRAG_TYPES.RECENTS}
            items={shownChatIds}
            strategy={chatListSortingStrategy}
          >
            {withLeavingSlot(
              shownChats.map((chatSession, index) => (
                <CurrentUrl
                  key={chatSession.id}
                  current={chatSession.id === currentChatId}
                >
                  <ChatButton
                    chatSession={chatSession}
                    draggable
                    jumpShortcut={
                      jumpHintModifier && index < JUMP_TO_CHAT_SHORTCUTS.length
                        ? {
                            label: formatHotkey(
                              `${jumpHintModifier}+${index + 1}`,
                              isMac,
                              keyNames
                            ),
                            width: isMac ? "2.5rem" : "4.5rem",
                          }
                        : undefined
                    }
                  />
                </CurrentUrl>
              )),
              leavingSlot
            )}
            {hasMore && (
              <div
                ref={sentinelRef}
                aria-hidden={!isLoadingMore}
                className={cn(
                  "transition-opacity duration-300",
                  isLoadingMore ? "opacity-100" : "opacity-40"
                )}
              >
                <SidebarLoader count={3} />
              </div>
            )}
          </SortableContext>
        )}
      </SidebarLayouts.Section>
    </div>
  );
}

/**
 * The shared chats the viewer opened in this page load, so they can move
 * between them and their own chats. It shows only when there is one.
 */
function SharedSection() {
  const t = useTranslations("sidebar");
  const chats = useOpenedSharedChats((state) => state.chats);
  if (chats.length === 0) return null;
  return (
    <SidebarLayouts.Section title={t("appSidebar.shared.title")}>
      {chats.map((chat) => (
        <SharedChatButton key={chat.id} chat={chat} />
      ))}
    </SidebarLayouts.Section>
  );
}

export default function AppSidebar() {
  const t = useTranslations("sidebar");
  const moveChatErrorMessage = t("appSidebar.moveChatError.message");
  const reorderProjectsErrorMessage = t(
    "appSidebar.reorderProjectsError.message"
  );
  const navigation = useNavigation();
  const homes = useWindowHomes();
  const deletion = usePlaygroundDeletion();
  useTrackChatRuns();

  const {
    chatSessions,
    refreshChatSessions,
    isLoading: isLoadingChatSessions,
    hasMore,
    isLoadingMore,
    loadMore,
  } = useChatSessions();
  const {
    projects,
    accountProjects,
    refreshProjects,
    isLoading: isLoadingProjects,
  } = useProjects();
  // Still need some context for stateful operations
  const { refreshCurrentProjectDetails, currentProjectId } =
    useProjectsContext();

  // A dropped custom-agent chat that waits for the user to confirm its move.
  const [pendingDrop, setPendingDrop] = useState<{
    chat: ChatSession;
    from: string;
    to: string;
    targetProjectId: number;
  } | null>(null);
  const moveCustomAgentModal = useCreateModal();

  const sensors = useSensors(
    useSensor(PointerSensor, {
      activationConstraint: {
        distance: 8,
      },
    }),
    useSensor(KeyboardSensor, {
      coordinateGetter: sortableKeyboardCoordinates,
    })
  );

  async function performChatMove(
    targetProjectId: number,
    chatSession: ChatSession
  ) {
    try {
      await handleMoveOperation({
        chatSession,
        targetProjectId,
        refreshChatSessions,
        refreshCurrentProjectDetails,
        fetchProjects: refreshProjects,
        currentProjectId,
      });
      const projectRefreshPromise = currentProjectId
        ? refreshCurrentProjectDetails()
        : refreshProjects();
      await Promise.all([refreshChatSessions(), projectRefreshPromise]);
    } catch (error) {
      console.error("Failed to move chat:", error);
      throw error;
    }
  }

  const chatDrag = useChatDrag({ recents: chatSessions, projects });
  const { takeDrop, startMove, endMove } = chatDrag;
  const activeDrag = chatDrag.state.drag;
  // The project of the list the dragged chat shows in, so its copy keeps that
  // list's indent.
  const dragShownListId = activeDrag
    ? (activeDrag.to ?? activeDrag.from)
    : null;
  const dragShownProject =
    dragShownListId === null
      ? undefined
      : projects.find(
          (project) => project.id === projectIdOfChatList(dragShownListId)
        );

  // The project that is dragged to a new place in the order, if one is.
  const [draggedProjectId, setDraggedProjectId] = useState<number | null>(null);
  const draggedProject =
    projects.find((project) => project.id === draggedProjectId) ?? null;
  const projectDragged = draggedProjectId !== null;
  const projectOrderIds = useMemo(
    () => projects.map((project) => projectOrderDragId(project.id)),
    [projects]
  );

  // Each save sends the whole order, so the saves go one at a time, in drop
  // order: an earlier one that arrived late would put its older order back.
  const orderSaves = useRef<Promise<void>>(Promise.resolve());
  const lastOrderSave = useRef(0);

  // The drop of a project gives it the place of the project it was let go
  // over. The list shows the new order at once; a failed save shows the
  // server's order again.
  const handleProjectDrop = useCallback(
    async (event: DragEndEvent) => {
      setDraggedProjectId(null);
      const moved = projectIdOfOrderDrag(event.active.id);
      const target = event.over ? projectIdOfOrderDrag(event.over.id) : null;
      if (moved === null || target === null || moved === target) return;
      const from = accountProjects.findIndex((project) => project.id === moved);
      const to = accountProjects.findIndex((project) => project.id === target);
      if (from === -1 || to === -1) return;
      const ordered = arrayMove(accountProjects, from, to);
      void refreshProjects(ordered, { revalidate: false });
      const saveId = ++lastOrderSave.current;
      const save = orderSaves.current.then(async () => {
        try {
          await setProjectOrder(ordered.map((project) => project.id));
        } catch (error) {
          console.error("Failed to reorder projects:", error);
          showErrorNotification(reorderProjectsErrorMessage);
          // A later drop waits to save the whole order it shows; the
          // server's order would replace that one in the list.
          if (saveId === lastOrderSave.current) await refreshProjects();
        }
      });
      orderSaves.current = save;
      await save;
    },
    [accountProjects, refreshProjects, reorderProjectsErrorMessage]
  );

  // The drop moves the chat to the list it was let go over. The lists order
  // chats by recency, so the place inside the list is not kept.
  const handleChatDragEnd = useCallback(
    async (event: DragEndEvent) => {
      if (projectIdOfOrderDrag(event.active.id) !== null) {
        await handleProjectDrop(event);
        return;
      }
      const drop = takeDrop(event);
      if (!drop) return;
      const { chat, from, to } = drop;
      if (to === null || to === from) return;

      const targetProjectId = projectIdOfChatList(to);
      if (isFixtureId(chat.id) || isFixtureId(targetProjectId)) return;
      if (targetProjectId === null) {
        const moveId = startMove(chat, from, to);
        try {
          await removeChatSessionFromProject(chat.id);
          const projectRefreshPromise = currentProjectId
            ? refreshCurrentProjectDetails()
            : refreshProjects();
          await Promise.all([refreshChatSessions(), projectRefreshPromise]);
        } catch (error) {
          endMove(moveId);
          console.error("Failed to remove chat from project:", error);
        }
        return;
      }

      if (shouldShowMoveModal(chat)) {
        setPendingDrop({ chat, from, to, targetProjectId });
        moveCustomAgentModal.toggle(true);
        return;
      }

      const moveId = startMove(chat, from, to);
      try {
        await performChatMove(targetProjectId, chat);
      } catch (error) {
        endMove(moveId);
        showErrorNotification(moveChatErrorMessage);
      }
    },
    [
      handleProjectDrop,
      takeDrop,
      startMove,
      endMove,
      currentProjectId,
      refreshChatSessions,
      refreshCurrentProjectDetails,
      refreshProjects,
      moveChatErrorMessage,
      moveCustomAgentModal.toggle,
    ]
  );

  const pathname = usePathname();
  const activeWindow = useSidebarWindow();
  const [peekWindow, setPeekWindow] = useState<string | null>(null);
  const shownWindow = peekWindow ?? activeWindow;
  const chatShown = ![
    "agents",
    "scheduled",
    "customize",
    "settings",
    "library",
    "admin",
  ].includes(shownWindow);
  const activeSidebarTab = useAppPosition();
  const createProjectModal = useCreateModal();

  const newProjectButton = (
    <SidebarTab
      icon={SvgFolderPlus}
      onClick={() => createProjectModal.toggle(true)}
      interaction={createProjectModal.isOpen ? "hover" : undefined}
      variant="sidebar-light"
    >
      {t("appSidebar.newProject.label")}
    </SidebarTab>
  );

  return (
    // The chat shortcuts also read the drag state: they jump to the chats as
    // Recents shows them.
    <ChatDragProvider value={chatDrag.state} overId={chatDrag.overId}>
      {/* One menu for every window, so a peek docking or a window switch keeps
        an open search; the Chat sidebar shows its trigger. */}
      <ChatSearchCommandMenu>
        <ChatShortcuts />
        <createProjectModal.Provider>
          <CreateProjectModal />
        </createProjectModal.Provider>

        <moveCustomAgentModal.Provider>
          <MoveCustomAgentChatModal
            onCancel={() => {
              moveCustomAgentModal.toggle(false);
              setPendingDrop(null);
            }}
            onConfirm={async (doNotShowAgain: boolean) => {
              if (doNotShowAgain && typeof window !== "undefined") {
                window.localStorage.setItem(
                  LOCAL_STORAGE_KEYS.HIDE_MOVE_CUSTOM_AGENT_MODAL,
                  "true"
                );
              }
              const drop = pendingDrop;
              moveCustomAgentModal.toggle(false);
              setPendingDrop(null);
              if (drop) {
                const moveId = startMove(drop.chat, drop.from, drop.to);
                try {
                  await performChatMove(drop.targetProjectId, drop.chat);
                } catch (error) {
                  endMove(moveId);
                  showErrorNotification(moveChatErrorMessage);
                }
              }
            }}
          />
        </moveCustomAgentModal.Provider>

        <SidebarLayouts.Root
          peek={peekWindow}
          onPeekChange={setPeekWindow}
          rail={<AppRail />}
        >
          {shownWindow === "agents" ? (
            <>
              <BrandedSidebarHeader railWindow="agents" />
              <AgentsSidebarContent sensors={sensors} />
            </>
          ) : shownWindow === "scheduled" ? (
            <>
              <BrandedSidebarHeader railWindow="scheduled" />
              <ScheduledTasksSidebarContent />
            </>
          ) : shownWindow === "library" ? (
            <>
              <BrandedSidebarHeader railWindow="library" />
              <LibrarySidebarContent />
            </>
          ) : shownWindow === "customize" ? (
            <>
              <BrandedSidebarHeader railWindow="customize" />
              <CustomizeSidebarContent />
            </>
          ) : shownWindow === "settings" ? (
            <>
              <BrandedSidebarHeader railWindow="settings" />
              <SettingsSidebarContent />
            </>
          ) : shownWindow === "admin" ? (
            <AdminSidebarContent />
          ) : null}
          <KeptPage shown={chatShown}>
            <BrandedSidebarHeader railWindow="chat">
              <div data-testid="AppSidebar/new-session">
                <SidebarTab
                  icon={SvgEditBig}
                  {...homes.chat}
                  selected={activeSidebarTab.isNewSession()}
                >
                  {t("appSidebar.newSession.label")}
                </SidebarTab>
              </div>
              <ChatSearchTrigger>
                {(open, isOpen) => (
                  <SidebarTab
                    icon={SvgSearchMenu}
                    selected={isOpen}
                    onClick={open}
                  >
                    {t("appSidebar.searchChats.label")}
                  </SidebarTab>
                )}
              </ChatSearchTrigger>
            </BrandedSidebarHeader>

            <SidebarLayouts.Body scrollKey="app-sidebar">
              <>
                <DndContext
                  sensors={sensors}
                  collisionDetection={chatCollisionDetection}
                  // Rows grow and shrink as the dragged chat joins and leaves a
                  // list, so the drop targets are measured on every frame.
                  measuring={{
                    droppable: { strategy: MeasuringStrategy.Always },
                  }}
                  modifiers={[
                    restrictToFirstScrollableAncestor,
                    restrictToVerticalAxis,
                  ]}
                  onDragStart={(event) => {
                    setDraggedProjectId(projectIdOfOrderDrag(event.active.id));
                    chatDrag.onDragStart(event);
                  }}
                  onDragOver={chatDrag.onDragOver}
                  onDragEnd={handleChatDragEnd}
                  onDragCancel={() => {
                    setDraggedProjectId(null);
                    chatDrag.cancel();
                  }}
                >
                  <ChatDropTargetsMeasure />
                  {/* As the list a dragged chat is over: the list that a
                      dragged project moves in shows its fill. */}
                  <div
                    className={cn(
                      "transition-colors duration-200 rounded-08",
                      projectDragged && "bg-background-tint-03"
                    )}
                  >
                    <SidebarLayouts.Section
                      title={t("appSidebar.projects.title")}
                      action={{
                        icon: SvgFolderPlus,
                        "aria-label": t("appSidebar.newProject.tooltip"),
                        onClick: () => createProjectModal.toggle(true),
                        interaction: createProjectModal.isOpen
                          ? "hover"
                          : "rest",
                      }}
                    >
                      {isLoadingProjects ? (
                        <SidebarLoader count={2} />
                      ) : (
                        <>
                          <SortableContext
                            id={PROJECT_ORDER_LIST_ID}
                            items={projectOrderIds}
                            strategy={verticalListSortingStrategy}
                          >
                            {projects.map((project) => (
                              <ProjectFolderButton
                                key={project.id}
                                project={project}
                              />
                            ))}
                          </SortableContext>
                          {projects.length === 0 && newProjectButton}
                        </>
                      )}
                    </SidebarLayouts.Section>
                  </div>

                  <SharedSection />

                  <RecentsSection
                    chatSessions={chatSessions}
                    isLoading={isLoadingChatSessions}
                    hasMore={hasMore}
                    isLoadingMore={isLoadingMore}
                    onLoadMore={loadMore}
                  />
                  {/* The copy that follows the pointer; after a drop it glides
                    to the row of the chat or the project. The floating shadow
                    tells it apart from a list whose drop highlight shares its
                    fill. */}
                  {typeof document !== "undefined" &&
                    createPortal(
                      <DragOverlay
                        className="rounded-08 shadow-box-01"
                        // With reduced motion, the copy does not glide to the
                        // row after a drop.
                        dropAnimation={
                          prefersReducedMotion() ? null : undefined
                        }
                      >
                        {draggedProject ? (
                          <ProjectDragPreview project={draggedProject} />
                        ) : activeDrag ? (
                          <ChatButton
                            chatSession={activeDrag.chat}
                            project={dragShownProject}
                            dragPreview
                          />
                        ) : null}
                      </DragOverlay>,
                      document.body
                    )}
                </DndContext>
              </>
            </SidebarLayouts.Body>
            <GettingStartedFooter />
            {deletion && (
              <SidebarLayouts.Footer>
                <ReadOnlyCard />
              </SidebarLayouts.Footer>
            )}
          </KeptPage>
        </SidebarLayouts.Root>
      </ChatSearchCommandMenu>
    </ChatDragProvider>
  );
}
