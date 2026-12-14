"use client";

import {
  useCallback,
  useContext,
  useMemo,
  useReducer,
  useRef,
  useState,
} from "react";
import { createPortal } from "react-dom";
import { humanReadableFormat } from "@opal/time";
import { BackendChatSession } from "@/app/app/types";
import { getLatestMessageChain } from "@/app/app/services/messageTree";
import { useLanguageModels } from "@/lib/languageModels/hooks";
import { cn } from "@opal/utils";
import { CHAT_COLUMN_ROW, CHAT_GUTTER } from "@/lib/chat/layout";
import ChatUI, { type ChatViewSource } from "@/sections/chat/ChatUI";
import ChatHistoryLoader from "@/sections/chat/ChatHistoryLoader";
import { IllustrationContent, RootLayout, Section } from "@opal/layouts";
import SvgNotFound from "@opal/illustrations/not-found";
import { Button, Presence, Text } from "@opal/components";
import { SvgChevronDown, SvgEditBig } from "@opal/icons";
import ChatScrollContainer, {
  type ChatScrollContainerHandle,
} from "@/lib/chatScroll/components/ChatScrollContainer";
import { useUser } from "@/providers/UserProvider";
import { Agent } from "@/lib/agents/types";
import { useAppPosition } from "@/lib/navigation/hooks";
import { MinimalOnyxDocument } from "@/lib/search/types";
import useOnMount from "@/hooks/useOnMount";
import BaseInputBar from "@/sections/input/BaseInputBar";
import TitleCrumbs from "@/layouts/chromes/TitleCrumbs";
import { AppWorkspaceElementsContext } from "@/layouts/chromes/AppWorkspace";
import {
  SourcesPanel,
  SourcesSelectionContext,
  type SourcesSelection,
} from "@/sections/chat/SourcesPanel";
import {
  addLoadedPublishedFiles,
  type ChatLoad,
  NO_LOADED_PUBLISHED_FILES,
  startChatLoad,
} from "@/lib/chat/publishedFiles";
import {
  useOpenArtifactFromUrl,
  usePublishedFiles,
  useSharedChatSession,
} from "@/lib/chat/hooks";
import { fetchSettledChatSession } from "@/lib/chat/sessionReadiness";
import { SharedChatContext } from "@/lib/chat/sharedChat";
import { ChatRightPanel } from "@/sections/chat/ChatRightPanel";
import {
  INITIAL_RIGHT_PANEL,
  RIGHT_PANEL_FILES_TAB,
  openCardFileAction,
  rightPanelReducer,
  showsFiles,
  showsSources,
} from "@/lib/chat/rightPanel";
import type { PublishedFile } from "@/app/app/services/streamingModels";
import {
  PublishedFilesPanelContext,
  type PublishedFilesPanel,
} from "@/sections/chat/PublishedFileCards";
import { useLocale, useTranslations } from "next-intl";

export interface SharedChatDisplayProps {
  chatSession: BackendChatSession | null;
  persona: Agent;
}

export default function SharedChatDisplay({
  chatSession,
  persona,
}: SharedChatDisplayProps) {
  const t = useTranslations("chat.sharedChat");
  // The page keeps the panel's state: a shared chat has no chat store entry
  const [rightPanel, dispatchRightPanel] = useReducer(
    rightPanelReducer,
    INITIAL_RIGHT_PANEL
  );
  const presentDocument = useCallback(
    (document: MinimalOnyxDocument) =>
      dispatchRightPanel({ type: "openDocument", document }),
    []
  );
  // The answer whose sources the panel shows
  const [sourcesNodeId, setSourcesNodeId] = useState<number | null>(null);
  const titleSlot =
    useContext(AppWorkspaceElementsContext)?.headerTitleSlot ?? null;

  // A shared chat has no live publishes: its load's list, or without one
  // its packets, gives the files. A reload's page of this chat gives a newer
  // list.
  const [reloaded, setReloaded] = useState<{
    page: BackendChatSession;
    chatLoad: ChatLoad;
  } | null>(null);
  // A running answer streams live, then shows its saved page.
  const {
    page: sharedPage,
    messageTree: sharedMessageTree,
    isStreaming,
  } = useSharedChatSession(chatSession);
  // The view scrolls as the owner's does: it follows a running answer (per
  // the viewer's setting) and offers a jump to the latest.
  const { user } = useUser();
  const tApp = useTranslations("chat.app");
  const scrollRef = useRef<ChatScrollContainerHandle>(null);
  const [showScrollButton, setShowScrollButton] = useState(false);
  const chat = useMemo(() => {
    if (!chatSession || !sharedPage || !sharedMessageTree) return null;
    // The server rendered the first page: sequence 0
    const loaded = addLoadedPublishedFiles(
      NO_LOADED_PUBLISHED_FILES,
      sharedPage,
      { sequence: 0, heldFileIds: new Set() }
    );
    return {
      sessionId: chatSession.chat_session_id,
      messageTree: sharedMessageTree,
      loadedPublishedFiles:
        reloaded?.page.chat_session_id === chatSession.chat_session_id
          ? addLoadedPublishedFiles(loaded, reloaded.page, reloaded.chatLoad)
          : loaded,
    };
  }, [chatSession, sharedPage, sharedMessageTree, reloaded]);
  const publishedFiles = usePublishedFiles(chat);
  const sessionId = chatSession?.chat_session_id ?? null;
  const reloadFiles = useCallback(async () => {
    if (sessionId === null) return;
    const chatLoad = startChatLoad(undefined);
    const page = await fetchSettledChatSession(sessionId, { shared: true });
    // A reload that started earlier and ended later keeps the newer list
    setReloaded((current) =>
      current && current.chatLoad.sequence > chatLoad.sequence
        ? current
        : { page, chatLoad }
    );
  }, [sessionId]);

  const openFile = useCallback(
    (file: PublishedFile, pinVersion = false) =>
      dispatchRightPanel(openCardFileAction(file, publishedFiles, pinVersion)),
    [publishedFiles]
  );
  useOpenArtifactFromUrl(sessionId, openFile);

  const isMounted = useOnMount();
  const appPosition = useAppPosition();

  // The shared viewer is authenticated, so the user-facing provider list is
  // available for resolving each model's provider icon, same as the live view.
  const { llmProviders } = useLanguageModels();

  // The list shows this tree, not the chat store's open chat.
  const source = useMemo<ChatViewSource | null>(
    () =>
      sharedMessageTree
        ? {
            messages: getLatestMessageChain(sharedMessageTree),
            messageTree: sharedMessageTree,
            chatState: isStreaming ? "streaming" : "input",
            error: null,
            loadError: null,
            hasOlderMessages: false,
          }
        : null,
    [sharedMessageTree, isStreaming]
  );

  if (!chatSession || !chat || !source) {
    return (
      <Section gap={0}>
        <Section flexDirection="column" alignItems="center" gap={4}>
          <IllustrationContent
            illustration={SvgNotFound}
            title={t("notFound.title")}
            description={t("notFound.description")}
          />
          <Button {...appPosition.linkToNewSession()} prominence="secondary">
            {t("newChatButton.label")}
          </Button>
        </Section>
      </Section>
    );
  }

  const { messageTree } = chat;
  const filesPanel: PublishedFilesPanel = {
    chatId: sessionId,
    openFile,
    showFiles: () =>
      dispatchRightPanel({ type: "showTab", tabId: RIGHT_PANEL_FILES_TAB }),
  };

  if (source.messages.length === 0) {
    return (
      <Section gap={0}>
        <Section flexDirection="column" alignItems="center" gap={4}>
          <IllustrationContent
            illustration={SvgNotFound}
            title={t("notFound.title")}
            description={t("emptyChat.description")}
          />
          <Button {...appPosition.linkToNewSession()} prominence="secondary">
            {t("newChatButton.label")}
          </Button>
        </Section>
      </Section>
    );
  }

  const sourcesSelection: SourcesSelection = {
    tree: messageTree,
    nodeId: sourcesNodeId,
    panel: rightPanel,
    dispatch: dispatchRightPanel,
    selectNode: setSourcesNodeId,
  };
  const sourcesNode =
    sourcesNodeId === null ? undefined : messageTree.get(sourcesNodeId);

  return (
    <SharedChatContext.Provider value={true}>
      <SourcesSelectionContext.Provider value={sourcesSelection}>
        <PublishedFilesPanelContext.Provider value={filesPanel}>
          {titleSlot &&
            createPortal(
              <SharedChatTitle chatSession={chatSession} />,
              titleSlot
            )}
          <RootLayout.RightPanel>
            <ChatRightPanel
              sessionId={chatSession.chat_session_id}
              state={rightPanel}
              dispatch={dispatchRightPanel}
              files={publishedFiles}
              open={showsFiles(rightPanel) || showsSources(rightPanel)}
              // The panel renders in the app chrome's slot, outside this page
              sources={
                <SourcesSelectionContext.Provider value={sourcesSelection}>
                  <SourcesPanel setPresentingDocument={presentDocument} />
                </SourcesSelectionContext.Provider>
              }
              hasSources={(sourcesNode?.documents?.length ?? 0) > 0}
              reloadFiles={reloadFiles}
            />
          </RootLayout.RightPanel>

          <Section
            justifyContent="start"
            alignItems="stretch"
            gap={0}
            className="overflow-hidden"
          >
            <ChatScrollContainer
              ref={scrollRef}
              // The shared view keeps its place apart from the owner's view
              // of the same chat.
              sessionId={`shared:${chatSession.chat_session_id}`}
              autoScroll={user?.preferences?.auto_scroll !== false}
              isStreaming={isStreaming}
              onScrollButtonVisibilityChange={setShowScrollButton}
            >
              {isMounted ? (
                <ChatUI
                  activeAgent={persona}
                  source={source}
                  llmProviders={llmProviders}
                  setPresentingDocument={presentDocument}
                />
              ) : (
                <Section
                  justifyContent="start"
                  height="auto"
                  gap={0}
                  padding={4}
                  className="flex-1 min-h-0"
                >
                  <ChatHistoryLoader className={CHAT_COLUMN_ROW} />
                </Section>
              )}
            </ChatScrollContainer>

            <Section
              height="auto"
              gap={0}
              padding={[0, 0, 4, 0]}
              className={cn("relative", CHAT_GUTTER)}
            >
              <div className="absolute -top-11 self-center">
                <Presence show={showScrollButton} width="fit">
                  <Button
                    icon={SvgChevronDown}
                    onClick={() => scrollRef.current?.scrollToBottom()}
                    aria-label={tApp("scrollToBottomButton.label")}
                    prominence="secondary"
                    size="sm"
                    rounding="full"
                  />
                </Presence>
              </div>
              <div className={CHAT_COLUMN_ROW}>
                <SharedChatInputBar />
              </div>
            </Section>
          </Section>
        </PublishedFilesPanelContext.Provider>
      </SourcesSelectionContext.Provider>
    </SharedChatContext.Provider>
  );
}

interface SharedChatTitleProps {
  chatSession: BackendChatSession;
}

/** The page header's title for a shared chat, and who shared it when. */
function SharedChatTitle({ chatSession }: SharedChatTitleProps) {
  const t = useTranslations("chat.sharedChat");
  const locale = useLocale();
  return (
    <Section
      flexDirection="row"
      justifyContent="between"
      alignItems="center"
      gap={2}
      height="fit"
    >
      <TitleCrumbs
        crumbs={[
          { key: "shared", label: t("header.shared.label"), truncate: false },
          {
            key: "chat",
            label: chatSession.description || t("header.untitledChat.title"),
            truncate: true,
          },
        ]}
      />
      <Section
        flexDirection="row"
        width="fit"
        height="fit"
        gap={1}
        className="max-md:hidden"
      >
        <Text
          font="secondary-body"
          color="text-03"
          wordWrap="whitespace-nowrap"
        >
          {t("header.sharedOn.text", {
            date: humanReadableFormat(chatSession.time_created, locale),
          })}
        </Text>
        {chatSession.owner_name && (
          <Text
            font="secondary-body"
            color="text-03"
            wordWrap="whitespace-nowrap"
          >
            {t("header.owner.text", { name: chatSession.owner_name })}
          </Text>
        )}
      </Section>
    </Section>
  );
}

/**
 * The chat input's shell, muted and locked: only the owner writes in a shared
 * chat.
 */
function SharedChatInputBar() {
  const t = useTranslations("chat.sharedChat.inputBar");
  const tInput = useTranslations("chat.input");
  const appPosition = useAppPosition();
  return (
    <div className="relative w-full">
      <div inert aria-hidden>
        <BaseInputBar
          onSubmit={() => false}
          isRunning={false}
          disabled
          placeholder={tInput("appInputBar.input.placeholder")}
        />
      </div>
      <div className="absolute inset-0 rounded-16 backdrop-blur-xs bg-background-neutral-00/50" />
      <div className="absolute inset-0">
        <Section flexDirection="row" gap={2} padding={2} wrap>
          <Button
            prominence="secondary"
            icon={SvgEditBig}
            {...appPosition.linkToNewSession()}
          >
            {t("startSessionButton.label")}
          </Button>
        </Section>
      </div>
    </div>
  );
}
