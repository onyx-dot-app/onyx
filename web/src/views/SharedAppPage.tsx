"use client";

import {
  useCallback,
  useContext,
  useEffect,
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
import { CHAT_COLUMN_ROW } from "@/lib/chat/layout";
import ChatUI, { type ChatViewSource } from "@/sections/chat/ChatUI";
import ChatShell, { ChatComposerSpacer } from "@/sections/chat/ChatShell";
import ChatHistoryLoader from "@/sections/chat/ChatHistoryLoader";
import { IllustrationContent, RootLayout, Section } from "@opal/layouts";
import SvgNotFound from "@opal/illustrations/not-found";
import { Button, Text } from "@opal/components";
import { SvgEditBig } from "@opal/icons";
import ChatScrollContainer, {
  type ChatScrollContainerHandle,
} from "@/lib/chatScroll/components/ChatScrollContainer";
import { useUser } from "@/providers/UserProvider";
import { Agent } from "@/lib/agents/types";
import { useAppPosition } from "@/lib/navigation/hooks";
import { useSubagentNavigation } from "@/lib/chat/subagents";
import { SubagentView } from "@/sections/chat/SubagentView";
import { useSharedChatDocumentTitle } from "@/lib/app/hooks";
import { MinimalOnyxDocument } from "@/lib/search/types";
import { useIsClient } from "@opal/hooks";
import ReadOnlyComposer from "@/sections/input/ReadOnlyComposer";
import { messageRowId } from "@/lib/chat/rowIds";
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
import { SharedChatContext, useOpenedSharedChats } from "@/lib/chat/sharedChat";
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

export interface SharedAppPageProps {
  chatSession: BackendChatSession | null;
  persona: Agent;
}

export default function SharedAppPage({
  chatSession,
  persona,
}: SharedAppPageProps) {
  const t = useTranslations("chat.sharedChat");
  useSharedChatDocumentTitle(
    chatSession
      ? t("documentTitle.text", {
          name: chatSession.description || t("header.untitledChat.title"),
        })
      : null
  );
  // An agent of the chat that the URL names shows in the chat's place
  const { shownId: shownSubagentId } = useSubagentNavigation();
  // The sidebar lists the shared chats opened in this page load
  const rememberSharedChat = useOpenedSharedChats((state) => state.remember);
  const sharedChatId = chatSession?.chat_session_id;
  const sharedChatTitle =
    chatSession?.description || t("header.untitledChat.title");
  // The shared chat's read carries no update time: its latest message's time
  // is when it last changed.
  const sharedChatUpdated =
    chatSession?.messages.at(-1)?.time_sent ?? chatSession?.time_created ?? "";
  const sharedChatRunning =
    !!chatSession?.is_processing || !!chatSession?.current_stream;
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- records the chat in the opened shared chats store that the sidebar reads
  useEffect(() => {
    if (sharedChatId)
      rememberSharedChat({
        id: sharedChatId,
        title: sharedChatTitle,
        timeUpdated: sharedChatUpdated,
        running: sharedChatRunning,
      });
  }, [
    sharedChatId,
    sharedChatTitle,
    sharedChatUpdated,
    sharedChatRunning,
    rememberSharedChat,
  ]);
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
    // The shared page that showed when the reload read: a page that loads
    // after it has the newer list.
    after: BackendChatSession | null;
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
  const scrollRef = useRef<ChatScrollContainerHandle>(null);
  const [showScrollButton, setShowScrollButton] = useState(false);
  const sharedPageRef = useRef(sharedPage);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- keeps the committed page in a ref that the async file reload reads after its fetch
  useEffect(() => {
    sharedPageRef.current = sharedPage;
  }, [sharedPage]);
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
        reloaded?.page.chat_session_id === chatSession.chat_session_id &&
        reloaded.after === sharedPage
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
        : { page, chatLoad, after: sharedPageRef.current }
    );
  }, [sessionId]);

  const openFile = useCallback(
    (file: PublishedFile, pinVersion = false) =>
      dispatchRightPanel(openCardFileAction(file, publishedFiles, pinVersion)),
    [publishedFiles]
  );
  useOpenArtifactFromUrl(sessionId, openFile);

  const isMounted = useIsClient();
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

  // The latest question's row, as the owner's page anchors its view
  const anchorMessage = source.messages.at(-2) ?? source.messages[0];
  // Place the view only once the saved row can be found in the DOM.
  const anchorSelector =
    isMounted && anchorMessage ? `#${messageRowId(anchorMessage)}` : undefined;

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
    // Each answer has its own filters, as the store's selection resets them
    selectNode: (nodeId) => {
      if (nodeId !== sourcesNodeId)
        dispatchRightPanel({ type: "resetSourcesFilters" });
      setSourcesNodeId(nodeId);
    },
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

          <Section justifyContent="start" gap={0} className="overflow-hidden">
            <ChatShell
              inChat
              jumpToLatest={{
                // An agent's view scrolls itself
                show: showScrollButton && !shownSubagentId,
                onClick: () => scrollRef.current?.scrollToBottom(),
              }}
              transcript={
                <Section justifyContent="start" gap={0}>
                  {shownSubagentId ? (
                    // One of the chat's agents, read-only as the chat is
                    <SubagentView
                      key={shownSubagentId}
                      sessionId={chatSession.chat_session_id}
                      agentId={shownSubagentId}
                      parentTitle={chatSession.description || null}
                      setPresentingDocument={presentDocument}
                      persona={persona}
                    />
                  ) : (
                    <ChatScrollContainer
                      ref={scrollRef}
                      // The shared view keeps its place apart from the owner's
                      // view of the same chat.
                      sessionId={`shared:${chatSession.chat_session_id}`}
                      // The chat opens at its latest turn whatever the
                      // viewer's auto-scroll setting, as the owner's does.
                      anchorSelector={anchorSelector}
                      autoScroll={user?.preferences?.auto_scroll !== false}
                      isStreaming={isStreaming}
                      onScrollButtonVisibilityChange={setShowScrollButton}
                      footer={<ChatComposerSpacer />}
                    >
                      {isMounted ? (
                        <ChatUI
                          activeAgent={persona}
                          source={source}
                          anchorNodeId={anchorMessage?.nodeId}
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
                  )}
                </Section>
              }
              composer={
                <SharedChatComposer
                  persona={persona}
                  modelName={
                    source.messages.findLast(
                      (message) => message.type === "assistant"
                    )?.modelDisplayName ??
                    chatSession.current_alternate_model ??
                    null
                  }
                />
              }
            />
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
  const sharedOn = humanReadableFormat(chatSession.time_created, locale);
  return (
    <TitleCrumbs
      crumbs={[
        { key: "shared", label: t("header.shared.label"), truncate: false },
        {
          key: "chat",
          label: chatSession.description || t("header.untitledChat.title"),
          truncate: true,
        },
      ]}
      trailing={
        // 0.5rem more than the crumbs' own gap: it is a note, not a crumb
        <div className="shrink-0 ps-2 max-md:hidden">
          <Text
            as="p"
            font="secondary-body"
            color="text-03"
            wordWrap="whitespace-nowrap"
          >
            {chatSession.owner_name
              ? t("header.sharedOnBy.text", {
                  date: sharedOn,
                  name: chatSession.owner_name,
                })
              : t("header.sharedOn.text", { date: sharedOn })}
          </Text>
        </div>
      }
    />
  );
}

interface SharedChatComposerProps {
  persona: Agent;
  /** The latest answer's model, or the chat's. */
  modelName: string | null;
}

/**
 * The chat's composer, locked: only the owner writes in a shared chat. The
 * viewer can start a session of their own.
 */
function SharedChatComposer({ persona, modelName }: SharedChatComposerProps) {
  const t = useTranslations("chat.sharedChat.inputBar");
  const appPosition = useAppPosition();
  return (
    <ReadOnlyComposer agent={persona} modelName={modelName}>
      <Section flexDirection="row" gap={2} padding={2} wrap>
        <Section width="fit" height="fit" className="pointer-events-auto">
          <Button
            prominence="secondary"
            icon={SvgEditBig}
            {...appPosition.linkToNewSession()}
          >
            {t("startSessionButton.label")}
          </Button>
        </Section>
      </Section>
    </ReadOnlyComposer>
  );
}
