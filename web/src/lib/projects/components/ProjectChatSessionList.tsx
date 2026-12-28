"use client";

import { LineLoader } from "@opal/loaders";
import React, { useCallback, useMemo, useState } from "react";
import { useLocale, useTranslations } from "next-intl";
import { deleteChatSession } from "@/app/app/services/lib";
import {
  moveChatSession as moveChatSessionService,
  removeChatSessionFromProject as removeChatSessionFromProjectService,
} from "@/lib/projects/svc";
import { useProjectsContext } from "@/lib/projects/providers";
import { useAppPosition } from "@/lib/navigation/hooks";
import { ChatSession } from "@/app/app/types";
import AgentAvatar from "@/refresh-components/avatars/AgentAvatar";
import { useAgents } from "@/lib/agents/hooks";
import useChatSessions from "@/hooks/useChatSessions";
import {
  Button,
  Card,
  Dropdown,
  LineItemButton,
  ShadowDiv,
  Text,
  useCreateModal,
  type DropdownMenuItem,
  type DropdownView,
} from "@opal/components";
import { Hoverable } from "@opal/core";
import { DEFAULT_AGENT_ID, UNNAMED_CHAT } from "@/lib/constants";
import {
  SvgBubbleText,
  SvgChevronLeft,
  SvgFolder,
  SvgFolderIn,
  SvgMoreHorizontal,
  SvgTrash,
} from "@opal/icons";
import { timeAgo } from "@opal/time";
import type { IconFunctionComponent } from "@opal/types";
import { noProp } from "@/lib/utils";
import { showErrorNotification } from "@/lib/sidebar/utils";
import { MoveCustomAgentChatModal } from "@/lib/agents/components";
import { ConfirmationModalLayout } from "@opal/layouts";
import { useChatExportMenu } from "@/lib/chat/hooks";

const LS_HIDE_MOVE_CUSTOM_AGENT_MODAL_KEY = "onyx:hideMoveCustomAgentModal";

interface ProjectChatItemProps {
  chat: ChatSession;
  projectId: number;
  icon: IconFunctionComponent;
  afterRefresh: () => void;
}

function ProjectChatItem({
  chat,
  projectId,
  icon,
  afterRefresh,
}: ProjectChatItemProps) {
  const t = useTranslations("chat");
  const appPosition = useAppPosition();
  const tSidebar = useTranslations("sidebar");
  const locale = useLocale();
  const [menuOpen, setMenuOpen] = useState(false);
  const deleteModal = useCreateModal();
  const [pendingMoveProjectId, setPendingMoveProjectId] = useState<
    number | null
  >(null);
  const moveCustomAgentModal = useCreateModal();

  const lastUpdateTime = useMemo(
    () => timeAgo(chat.time_updated, locale),
    [chat.time_updated, locale]
  );

  const { refreshChatSessions, removeSession } = useChatSessions();
  const { fetchProjects, projects } = useProjectsContext();
  const { exportMenuItem } = useChatExportMenu(chat);

  const isChatUsingDefaultAgent = chat.persona_id === DEFAULT_AGENT_ID;

  const handleConfirmDelete = useCallback(
    async (e: React.MouseEvent<HTMLButtonElement>) => {
      e.stopPropagation();
      try {
        await deleteChatSession(chat.id);
      } catch (error) {
        console.error("Failed to delete chat:", error);
        showErrorNotification(tSidebar("chatButton.deleteError.message"));
        deleteModal.toggle(false);
        setMenuOpen(false);
        return;
      }
      removeSession(chat.id);
      await refreshChatSessions();
      await fetchProjects();
      deleteModal.toggle(false);
      setMenuOpen(false);
      afterRefresh();
    },
    [
      chat,
      refreshChatSessions,
      removeSession,
      fetchProjects,
      afterRefresh,
      deleteModal,
      tSidebar,
    ]
  );

  const performMove = useCallback(
    async (targetProjectId: number) => {
      await moveChatSessionService(targetProjectId, chat.id);
      await fetchProjects();
      await refreshChatSessions();
      setMenuOpen(false);
      afterRefresh();
    },
    [chat.id, fetchProjects, refreshChatSessions, afterRefresh]
  );

  const handleMoveChatSession = useCallback(
    async (item: { id: number; label: string }) => {
      const hideModal =
        typeof window !== "undefined" &&
        window.localStorage.getItem(LS_HIDE_MOVE_CUSTOM_AGENT_MODAL_KEY) ===
          "true";

      if (!isChatUsingDefaultAgent && !hideModal) {
        setPendingMoveProjectId(item.id);
        moveCustomAgentModal.toggle(true);
        return;
      }

      await performMove(item.id);
    },
    [isChatUsingDefaultAgent, performMove, moveCustomAgentModal]
  );

  const handleRemoveFromProject = useCallback(async () => {
    await removeChatSessionFromProjectService(chat.id);
    await fetchProjects();
    await refreshChatSessions();
    afterRefresh();
    setMenuOpen(false);
  }, [chat.id, fetchProjects, refreshChatSessions, afterRefresh]);

  const moveView: DropdownView = {
    search: {
      placeholder: tSidebar("chatButton.projectSearchInput.placeholder"),
    },
    items: [
      {
        kind: "action",
        id: "back",
        pinned: true,
        icon: SvgChevronLeft,
        title: tSidebar("chatButton.moveToProject.label"),
        onSelect: (views) => views.pop(),
      },
      ...projects
        .filter((candidate) => candidate.id !== projectId)
        .map(
          (target): DropdownMenuItem => ({
            kind: "action",
            id: `project-${target.id}`,
            icon: SvgFolder,
            title: target.name,
            onSelect: () =>
              handleMoveChatSession({ id: target.id, label: target.name }),
          })
        ),
    ],
  };
  const menuItems: DropdownMenuItem[] = [
    {
      kind: "action",
      id: "move",
      icon: SvgFolderIn,
      title: tSidebar("chatButton.moveToProject.label"),
      onSelect: (views) => views.push("move"),
    },
    exportMenuItem,
    {
      kind: "action",
      id: "remove",
      icon: SvgFolder,
      title: tSidebar("chatButton.removeFromProject.label", {
        projectName:
          projects.find((p) => p.id === projectId)?.name ??
          t("projects.chatItem.projectFallback.label"),
      }),
      onSelect: handleRemoveFromProject,
    },
    {
      kind: "group",
      items: [
        {
          kind: "action",
          id: "delete",
          icon: SvgTrash,
          danger: true,
          title: tSidebar("chatButton.delete.label"),
          onSelect: () => deleteModal.toggle(true),
        },
      ],
    },
  ];

  return (
    <>
      <deleteModal.Provider>
        <ConfirmationModalLayout
          title={tSidebar("chatButton.deleteConfirmation.title")}
          icon={SvgTrash}
          onClose={() => deleteModal.toggle(false)}
          submit={
            <Button variant="danger" onClick={handleConfirmDelete}>
              {tSidebar("chatButton.deleteConfirmation.confirmButton.label")}
            </Button>
          }
        >
          {tSidebar("chatButton.deleteConfirmation.description")}
        </ConfirmationModalLayout>
      </deleteModal.Provider>

      <moveCustomAgentModal.Provider>
        <MoveCustomAgentChatModal
          onCancel={() => {
            moveCustomAgentModal.toggle(false);
            setPendingMoveProjectId(null);
          }}
          onConfirm={async (doNotShowAgain) => {
            if (doNotShowAgain && typeof window !== "undefined") {
              window.localStorage.setItem(
                LS_HIDE_MOVE_CUSTOM_AGENT_MODAL_KEY,
                "true"
              );
            }
            const target = pendingMoveProjectId;
            moveCustomAgentModal.toggle(false);
            setPendingMoveProjectId(null);
            if (target != null) await performMove(target);
          }}
        />
      </moveCustomAgentModal.Provider>

      <Hoverable.Root group={chat.id} width="full">
        <LineItemButton
          font="main-ui-action"
          {...appPosition.linkToChat(chat.id)}
          group={chat.id}
          icon={icon}
          title={chat.name || UNNAMED_CHAT}
          description={
            lastUpdateTime
              ? t("projects.chatItem.lastMessage.description", {
                  time: lastUpdateTime,
                })
              : undefined
          }
          interaction={menuOpen ? "active" : undefined}
          rightChildren={
            <Hoverable.Item group={chat.id} variant="appear-on-hover">
              <Dropdown
                width={60}
                side="right"
                align="end"
                open={menuOpen}
                onOpenChange={setMenuOpen}
              >
                <div
                  role="presentation"
                  onClick={(e) => {
                    e.preventDefault();
                    e.stopPropagation();
                  }}
                >
                  <Dropdown.Trigger asChild>
                    <Button
                      icon={SvgMoreHorizontal}
                      size="sm"
                      prominence="tertiary"
                      aria-label={tSidebar("chatButton.options.label")}
                    />
                  </Dropdown.Trigger>
                </div>
                <Dropdown.Data
                  label={tSidebar("chatButton.options.label")}
                  items={menuItems}
                  views={{ move: moveView }}
                />
              </Dropdown>
            </Hoverable.Item>
          }
        />
      </Hoverable.Root>
    </>
  );
}

export default function ProjectChatSessionList() {
  const t = useTranslations("chat");
  const {
    currentProjectDetails,
    currentProjectId,
    refreshCurrentProjectDetails,
    isLoadingProjectDetails,
  } = useProjectsContext();
  const { agents } = useAgents();

  const projectChats: ChatSession[] = useMemo(() => {
    const sessions = currentProjectDetails?.project?.chat_sessions || [];
    return [...sessions].sort(
      (a, b) =>
        new Date(b.time_updated).getTime() - new Date(a.time_updated).getTime()
    );
  }, [currentProjectDetails?.project?.chat_sessions]);

  if (!currentProjectId) return null;

  return (
    // The title stays; only the chats scroll, and fade at each end. The scroll
    // area has the full width of the page, so its scrollbar is at the page's
    // edge; the title and the chats keep the width of the page's column,
    // inside the page's side gutter.
    <div className="flex flex-col h-full min-h-0 pt-6">
      <div className="px-2 sm:px-4">
        <div className="w-full max-w-(--app-page-main-content-width) mx-auto px-3 py-2">
          <Text as="p" font="secondary-body" color="text-02">
            {t("projects.sessionList.recentChats.title")}
          </Text>
        </div>
      </div>

      <ShadowDiv
        variant="mask"
        containerClassName="flex-1"
        // A list that overflows keeps its scroll, with the bounce at each
        // end, and does not pass it to the page. It scrolls only up and down:
        // `overflow-y: auto` alone makes the other axis scroll (and bounce).
        // The same gutter at both sides: a scrollbar that takes width (not
        // an overlay one) then keeps the chats in line with the title.
        className="flex-1 min-h-0 px-2 sm:px-4 overflow-x-hidden overscroll-x-none data-[overflowing]:overscroll-y-contain [scrollbar-gutter:stable_both-edges]"
      >
        <div className="w-full max-w-(--app-page-main-content-width) mx-auto">
          {isLoadingProjectDetails && !currentProjectDetails ? (
            <LineLoader height={9} />
          ) : projectChats.length === 0 ? (
            <Card rounding={3} border="dashed" color="transparent" padding={2}>
              <div className="p-1">
                <Text as="p" font="secondary-body" color="text-02">
                  {t("projects.sessionList.empty.message")}
                </Text>
              </div>
            </Card>
          ) : (
            projectChats.map((chat) => {
              const personaIdToFeatured =
                currentProjectDetails?.persona_id_to_is_featured || {};
              const isFeatured = personaIdToFeatured[chat.persona_id];
              const agent =
                isFeatured === false
                  ? agents.find((a) => a.id === chat.persona_id)
                  : undefined;
              const icon: IconFunctionComponent = agent
                ? ((() => (
                    <AgentAvatar agent={agent} size={18} />
                  )) as IconFunctionComponent)
                : SvgBubbleText;

              return (
                <div
                  key={chat.id}
                  className="px-1"
                  data-testid="ProjectChatItem"
                >
                  <ProjectChatItem
                    chat={chat}
                    projectId={currentProjectId}
                    icon={icon}
                    afterRefresh={refreshCurrentProjectDetails}
                  />
                </div>
              );
            })
          )}
        </div>
      </ShadowDiv>
    </div>
  );
}
