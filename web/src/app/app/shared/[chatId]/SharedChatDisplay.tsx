"use client";

import {
  Fragment,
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
import { BackendChatSession, type Message } from "@/app/app/types";
import { getLatestMessageChain } from "@/app/app/services/messageTree";
import HumanMessage from "@/lib/timeline/chat/message/HumanMessage";
import { ErrorBanner } from "@/lib/timeline/chat/message/ErrorBanner";
import AgentMessage from "@/lib/timeline/chat/message/messageComponents/AgentMessage";
import MultiModelResponseView from "@/lib/timeline/chat/message/MultiModelResponseView";
import { getMultiModelResponses } from "@/lib/timeline/chat/message/multiModel";
import { useLanguageModels } from "@/lib/languageModels/hooks";
import { buildModelProviderLookup } from "@/lib/languageModels/options";
import { cn } from "@opal/utils";
import {
  CHAT_COLUMN_ROW,
  CHAT_GUTTER,
  groupChatTurns,
} from "@/lib/chat/layout";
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
import { ToolRequestDeciderContext } from "@/lib/chat/toolApprovals";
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
  const tApp = useTranslations("chat.app");
  const scrollRef = useRef<ChatScrollContainerHandle>(null);
  const [showScrollButton, setShowScrollButton] = useState(false);
  const sharedPageRef = useRef(sharedPage);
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

  const isMounted = useOnMount();
  const appPosition = useAppPosition();

  // The shared viewer is authenticated, so the user-facing provider list is
  // available for resolving each model's provider icon, same as the live view.
  const { llmProviders } = useLanguageModels();
  const modelProviderLookup = useMemo(
    () => buildModelProviderLookup(llmProviders),
    [llmProviders]
  );

  const messages = useMemo(
    () => (sharedMessageTree ? getLatestMessageChain(sharedMessageTree) : []),
    [sharedMessageTree]
  );
  const turns = useMemo(() => groupChatTurns(messages), [messages]);

  if (!chatSession || !chat) {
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
  // The latest answer shows its actions without hover: the last row, or
  // every response of a multi-model turn after the last question.
  const latestUserIndex = messages.findLastIndex((m) => m.type === "user");

  const firstMessage = messages[0];
  const filesPanel: PublishedFilesPanel = {
    chatId: sessionId,
    openFile,
    showFiles: () =>
      dispatchRightPanel({ type: "showTab", tabId: RIGHT_PANEL_FILES_TAB }),
  };

  if (firstMessage === undefined) {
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

  // Only the owner decides the chat's requests, and not from here.
  function renderMessage(
    message: Message,
    i: number,
    multiModelResponses: ReturnType<typeof getMultiModelResponses>
  ) {
    if (message.type === "user") {
      return (
        <Fragment key={message.nodeId}>
          <div className={CHAT_COLUMN_ROW}>
            <HumanMessage
              content={message.message}
              files={message.files}
              mentions={message.mentions}
              setPresentingDocument={presentDocument}
              timeSent={message.timeSent}
              messageId={message.messageId}
              nodeId={message.nodeId}
            />
          </div>
          {multiModelResponses && (
            <div className="w-full">
              <MultiModelResponseView
                responses={multiModelResponses}
                chatState={{
                  agent: persona,
                  docs: [],
                  citations: undefined,
                  setPresentingDocument: presentDocument,
                }}
                llmManager={null}
                parentMessage={message}
                readOnly
                alwaysShowFooter={i === latestUserIndex}
              />
            </div>
          )}
        </Fragment>
      );
    }

    // The follow-up continues the turn, as T3 Code shows it
    if (message.type === "agent_results") return null;

    const previousMessage = i !== 0 ? messages[i - 1] : null;
    if (previousMessage?.type === "user" && multiModelResponses) {
      return null;
    }

    if (message.type === "assistant" || message.type === "error") {
      return (
        <div key={message.messageId} className={CHAT_COLUMN_ROW}>
          {(message.type !== "error" || message.packets.length > 0) && (
            <AgentMessage
              rawPackets={message.packets}
              packetCount={message.packetCount}
              restoredPacketCount={message.restoredPacketCount}
              chatState={{
                agent: persona,
                docs: message.documents,
                citations: message.citations,
                setPresentingDocument: presentDocument,
                researchType: message.researchType,
                // Shared payload carries the model as `modelDisplayName`,
                // not `overridden_model`. Surface it in the read-only footer.
                overriddenModel: message.modelDisplayName ?? undefined,
                overriddenModelProvider: message.modelDisplayName
                  ? modelProviderLookup.get(message.modelDisplayName)
                  : undefined,
              }}
              nodeId={message.nodeId}
              messageId={message.messageId}
              llmManager={null}
              otherMessagesCanSwitchTo={undefined}
              onMessageSelection={undefined}
              parentMessage={previousMessage}
              processingDurationSeconds={message.processingDurationSeconds}
              // A failed response's time sits in the error's toolbar, under
              // the error.
              timeSent={message.type === "error" ? undefined : message.timeSent}
              hideFooter={
                message.type === "error" ||
                messages[i + 1]?.type === "agent_results"
              }
              followedByNotice={message.type === "error"}
              alwaysShowFooter={i === messages.length - 1}
              disableTTS={message.type === "error"}
            />
          )}
          {message.type === "error" && (
            <ErrorBanner
              error={message.errorMessage ?? ""}
              errorCode={message.errorCode ?? undefined}
              isRetryable={message.isRetryable ?? true}
              details={message.errorDetails ?? undefined}
              stackTrace={message.stackTrace}
              timeSent={message.timeSent}
              alwaysShowFooter={i === messages.length - 1}
            />
          )}
        </div>
      );
    }

    return null;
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
    <ToolRequestDeciderContext.Provider value={false}>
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
              sessionId={chatSession.chat_session_id}
              autoScroll={user?.preferences?.auto_scroll !== false}
              isStreaming={isStreaming}
              onScrollButtonVisibilityChange={setShowScrollButton}
            >
              {isMounted ? (
                <div className={cn("w-full", CHAT_GUTTER)}>
                  <Section
                    justifyContent="start"
                    height="auto"
                    gap={8}
                    padding={[4, 0, 8, 0]}
                  >
                    {turns.map((turn) => {
                      const multiModelResponses =
                        turn.first.type === "user"
                          ? getMultiModelResponses(
                              turn.first,
                              messageTree,
                              modelProviderLookup
                            )
                          : null;
                      return (
                        <Section
                          key={turn.first.nodeId}
                          justifyContent="start"
                          height="auto"
                          gap={8}
                        >
                          {turn.rows.map((message, offset) =>
                            renderMessage(
                              message,
                              turn.startIndex + offset,
                              multiModelResponses
                            )
                          )}
                        </Section>
                      );
                    })}
                  </Section>
                </div>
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
    </ToolRequestDeciderContext.Provider>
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
