"use client";

import { useNavigation, usePathname } from "@opal/navigation";
import {
  useCallback,
  useState,
  useEffect,
  useLayoutEffect,
  useRef,
} from "react";
import type { Route } from "next";
import { useTranslations } from "next-intl";
import ChatButton from "@/sections/sidebar/ChatButton";
import { useTrackChatRuns } from "@/lib/chat/hooks";
import { DragEndEvent } from "@dnd-kit/core";
import {
  DndContext,
  KeyboardSensor,
  PointerSensor,
  useSensor,
  useSensors,
  pointerWithin,
} from "@dnd-kit/core";
import { sortableKeyboardCoordinates } from "@dnd-kit/sortable";
import { useDroppable } from "@dnd-kit/core";
import {
  restrictToFirstScrollableAncestor,
  restrictToVerticalAxis,
} from "@dnd-kit/modifiers";
import useChatSessions from "@/hooks/useChatSessions";
import { useProjects } from "@/lib/projects/hooks";
import { ProjectFolderButton } from "@/lib/projects/components";
import { CreateProjectModal } from "@/lib/projects/components";
import { MoveCustomAgentChatModal } from "@/lib/agents/components";
import { useProjectsContext } from "@/lib/projects/providers";
import { removeChatSessionFromProject } from "@/lib/projects/svc";
import type { Project } from "@/lib/projects/types";
import { SidebarLoader } from "@opal/loaders";
import { SidebarLayouts } from "@opal/layouts";
import BrandedSidebarHeader from "@/sections/sidebar/BrandedSidebarHeader";
import { Button as OpalButton, Text } from "@opal/components";
import { cn } from "@opal/utils";
import { DRAG_TYPES, LOCAL_STORAGE_KEYS } from "@/lib/sidebar/constants";
import {
  shouldShowMoveModal,
  showErrorNotification,
} from "@/lib/sidebar/utils";
import { handleMoveOperation } from "@/lib/sidebar/svc";
import { SidebarTab } from "@opal/components";
import { ChatSession } from "@/app/app/types";
import { useAppPosition } from "@/lib/navigation/hooks";
import { useCreateModal } from "@opal/components";
import {
  SvgClock,
  SvgEditBig,
  SvgFolderPlus,
  SvgPlus,
  SvgSearchMenu,
} from "@opal/icons";
import {
  NEW_SCHEDULED_TASK_PATH,
  SCHEDULED_TASKS_PATH,
} from "@/lib/scheduledTasks/paths";
import ScheduledTasksSidebarContent from "@/sections/scheduledTasks/ScheduledTasksSidebarContent";
import ChatSearchCommandMenu, {
  ChatSearchTrigger,
} from "@/sections/sidebar/ChatSearchCommandMenu";
import ChatShortcuts, {
  useChatJumpHint,
} from "@/sections/sidebar/ChatShortcuts";
import { JUMP_TO_CHAT_SHORTCUTS } from "@/lib/shortcuts/constants";
import { formatHotkey } from "@/lib/shortcuts/utils";
import { useChatShortcutActions } from "@/lib/shortcuts/hooks";
import { useSidebarWindow } from "@/lib/sidebar/hooks";
import AppRail from "@/sections/sidebar/AppRail";
import AgentsSidebarContent from "@/sections/sidebar/AgentsSidebarContent";
import CustomizeSidebarContent from "@/sections/customize/CustomizeSidebarContent";
import SettingsSidebarContent from "@/sections/settings/SettingsSidebarContent";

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
  const { modifier: jumpHintModifier, isMac } = useChatJumpHint();
  const keyNames = {
    ctrl: t("chatSearch.keys.ctrl"),
    alt: t("chatSearch.keys.alt"),
    shift: t("chatSearch.keys.shift"),
  };
  const { setNodeRef, isOver } = useDroppable({
    id: DRAG_TYPES.RECENTS,
    data: {
      type: DRAG_TYPES.RECENTS,
    },
  });

  // Sentinel ref for IntersectionObserver-based infinite scroll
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
        isOver && "bg-background-tint-03"
      )}
    >
      <SidebarLayouts.Section title={t("appSidebar.recents.title")}>
        {isLoading ? (
          <SidebarLoader count={5} />
        ) : chatSessions.length === 0 ? (
          <div className="px-3">
            <Text as="p" color="text-01">
              {t("appSidebar.recents.empty.text")}
            </Text>
          </div>
        ) : (
          <>
            {chatSessions.map((chatSession, index) => (
              <ChatButton
                key={chatSession.id}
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
            ))}
            {hasMore && (
              <div
                ref={sentinelRef}
                // Waiting to scroll into view, nothing is loading yet.
                aria-hidden={!isLoadingMore}
                className={cn(
                  "transition-opacity duration-300",
                  isLoadingMore ? "opacity-100" : "opacity-40"
                )}
              >
                <SidebarLoader count={3} />
              </div>
            )}
          </>
        )}
      </SidebarLayouts.Section>
    </div>
  );
}

export default function AppSidebar() {
  const t = useTranslations("sidebar");
  const moveChatErrorMessage = t("appSidebar.moveChatError.message");
  const navigation = useNavigation();
  const tScheduledTasks = useTranslations("scheduledTasks");
  const { resetNewSession } = useChatShortcutActions();
  useTrackChatRuns();

  // Use SWR hooks for data fetching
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
    refreshProjects,
    isLoading: isLoadingProjects,
  } = useProjects();
  // Still need some context for stateful operations
  const { refreshCurrentProjectDetails, currentProjectId } =
    useProjectsContext();

  // State for custom agent modal
  const [pendingMoveChatSession, setPendingMoveChatSession] =
    useState<ChatSession | null>(null);
  const [pendingMoveProjectId, setPendingMoveProjectId] = useState<
    number | null
  >(null);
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

  // Perform the actual move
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

  // Handle chat to project drag and drop
  const handleChatProjectDragEnd = useCallback(
    async (event: DragEndEvent) => {
      const { active, over } = event;
      if (!over) return;

      const activeData = active.data.current;
      const overData = over.data.current;

      if (!activeData || !overData) {
        return;
      }

      // Check if we're dragging a chat onto a project
      if (
        activeData?.type === DRAG_TYPES.CHAT &&
        overData?.type === DRAG_TYPES.PROJECT
      ) {
        const chatSession = activeData.chatSession as ChatSession;
        const targetProject = overData.project as Project;
        const sourceProjectId = activeData.projectId;

        // Don't do anything if dropping on the same project
        if (sourceProjectId === targetProject.id) {
          return;
        }

        if (shouldShowMoveModal(chatSession)) {
          setPendingMoveChatSession(chatSession);
          setPendingMoveProjectId(targetProject.id);
          moveCustomAgentModal.toggle(true);
          return;
        }

        try {
          await performChatMove(targetProject.id, chatSession);
        } catch (error) {
          showErrorNotification(moveChatErrorMessage);
        }
      }

      // Check if we're dragging a chat from a project to the Recents section
      if (
        activeData?.type === DRAG_TYPES.CHAT &&
        overData?.type === DRAG_TYPES.RECENTS
      ) {
        const chatSession = activeData.chatSession as ChatSession;
        const sourceProjectId = activeData.projectId;

        // Only remove from project if it was in a project
        if (sourceProjectId) {
          try {
            await removeChatSessionFromProject(chatSession.id);
            const projectRefreshPromise = currentProjectId
              ? refreshCurrentProjectDetails()
              : refreshProjects();
            await Promise.all([refreshChatSessions(), projectRefreshPromise]);
          } catch (error) {
            console.error("Failed to remove chat from project:", error);
          }
        }
      }
    },
    [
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
  // The rail tab whose sidebar peeks while the sidebar is folded.
  const [peekWindow, setPeekWindow] = useState<string | null>(null);
  const shownWindow = peekWindow ?? activeWindow;
  const activeSidebarTab = useAppPosition();
  const createProjectModal = useCreateModal();

  const newProjectButton = (
    <SidebarTab
      icon={SvgFolderPlus}
      onClick={() => createProjectModal.toggle(true)}
      selected={createProjectModal.isOpen}
      variant="sidebar-light"
    >
      {t("appSidebar.newProject.label")}
    </SidebarTab>
  );

  return (
    // One menu for every window, so a peek docking or a window switch keeps
    // an open search; the Chat sidebar shows its trigger.
    <ChatSearchCommandMenu>
      <ChatShortcuts />
      <createProjectModal.Provider>
        <CreateProjectModal />
      </createProjectModal.Provider>

      <moveCustomAgentModal.Provider>
        <MoveCustomAgentChatModal
          onCancel={() => {
            moveCustomAgentModal.toggle(false);
            setPendingMoveChatSession(null);
            setPendingMoveProjectId(null);
          }}
          onConfirm={async (doNotShowAgain: boolean) => {
            if (doNotShowAgain && typeof window !== "undefined") {
              window.localStorage.setItem(
                LOCAL_STORAGE_KEYS.HIDE_MOVE_CUSTOM_AGENT_MODAL,
                "true"
              );
            }
            const chat = pendingMoveChatSession;
            const target = pendingMoveProjectId;
            moveCustomAgentModal.toggle(false);
            setPendingMoveChatSession(null);
            setPendingMoveProjectId(null);
            if (chat && target != null) {
              try {
                await performChatMove(target, chat);
              } catch (error) {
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
            <BrandedSidebarHeader />
            <AgentsSidebarContent sensors={sensors} />
          </>
        ) : shownWindow === "scheduled" ? (
          <>
            <BrandedSidebarHeader>
              <div data-testid="AppSidebar/all-scheduled-tasks">
                <SidebarTab
                  icon={SvgClock}
                  {...navigation.linkTo(SCHEDULED_TASKS_PATH, {
                    scroll: false,
                  })}
                  selected={pathname === SCHEDULED_TASKS_PATH}
                >
                  {tScheduledTasks("list.all")}
                </SidebarTab>
              </div>
              <div data-testid="new-scheduled-task">
                <SidebarTab
                  icon={SvgPlus}
                  {...navigation.linkTo(NEW_SCHEDULED_TASK_PATH, {
                    scroll: false,
                  })}
                  selected={pathname === NEW_SCHEDULED_TASK_PATH}
                >
                  {tScheduledTasks("list.new")}
                </SidebarTab>
              </div>
            </BrandedSidebarHeader>
            <ScheduledTasksSidebarContent />
          </>
        ) : shownWindow === "customize" ? (
          <>
            <BrandedSidebarHeader />
            <CustomizeSidebarContent />
          </>
        ) : shownWindow === "settings" ? (
          <>
            <BrandedSidebarHeader />
            <SettingsSidebarContent />
          </>
        ) : (
          <>
            <BrandedSidebarHeader>
              <div data-testid="AppSidebar/new-session">
                <SidebarTab
                  icon={SvgEditBig}
                  href={activeSidebarTab.linkToNewSession().href}
                  selected={activeSidebarTab.isNewSession()}
                  onClick={(event) => {
                    const handledBefore = event.defaultPrevented;
                    activeSidebarTab.linkToNewSession().onClick(event);
                    if (!handledBefore && event.defaultPrevented)
                      resetNewSession();
                  }}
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
                {/* Wrap Projects and Recents in a shared DndContext for chat-to-project drag */}
                <DndContext
                  sensors={sensors}
                  collisionDetection={pointerWithin}
                  modifiers={[
                    restrictToFirstScrollableAncestor,
                    restrictToVerticalAxis,
                  ]}
                  onDragEnd={handleChatProjectDragEnd}
                >
                  {/* Projects */}
                  <SidebarLayouts.Section
                    title={t("appSidebar.projects.title")}
                    action={
                      <OpalButton
                        icon={SvgFolderPlus}
                        prominence="tertiary"
                        size="md"
                        tooltip={t("appSidebar.newProject.tooltip")}
                        onClick={() => createProjectModal.toggle(true)}
                      />
                    }
                  >
                    {isLoadingProjects ? (
                      <SidebarLoader count={2} />
                    ) : (
                      <>
                        {projects.map((project) => (
                          <ProjectFolderButton
                            key={project.id}
                            project={project}
                          />
                        ))}
                        {projects.length === 0 && newProjectButton}
                      </>
                    )}
                  </SidebarLayouts.Section>

                  {/* Recents */}
                  <RecentsSection
                    chatSessions={chatSessions}
                    isLoading={isLoadingChatSessions}
                    hasMore={hasMore}
                    isLoadingMore={isLoadingMore}
                    onLoadMore={loadMore}
                  />
                </DndContext>
              </>
            </SidebarLayouts.Body>
          </>
        )}
      </SidebarLayouts.Root>
    </ChatSearchCommandMenu>
  );
}
