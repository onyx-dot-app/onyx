"use client";

import { useCallback, useMemo, useReducer, useState } from "react";
import { humanReadableFormat } from "@opal/time";
import { BackendChatSession } from "@/app/app/types";
import { processRawChatHistory } from "@/app/app/services/lib";
import { getLatestMessageChain } from "@/app/app/services/messageTree";
import HumanMessage from "@/lib/timeline/chat/message/HumanMessage";
import { ErrorBanner } from "@/lib/timeline/chat/message/Resubmit";
import AgentMessage from "@/lib/timeline/chat/message/messageComponents/AgentMessage";
import MultiModelResponseView from "@/lib/timeline/chat/message/MultiModelResponseView";
import { getMultiModelResponses } from "@/lib/timeline/chat/message/multiModel";
import { useLanguageModels } from "@/lib/languageModels/hooks";
import { buildModelProviderLookup } from "@/lib/languageModels/options";
import ChatHistoryLoader from "@/sections/chat/ChatHistoryLoader";
import { IllustrationContent, RootLayout, Section } from "@opal/layouts";
import SvgNotFound from "@opal/illustrations/not-found";
import { Button, Text, useCreateModal } from "@opal/components";
import { Agent } from "@/lib/agents/types";
import { useAppPosition } from "@/lib/navigation/hooks";
import { MinimalOnyxDocument } from "@/lib/search/types";
import PreviewModal from "@/sections/modals/PreviewModal";
import useOnMount from "@/hooks/useOnMount";
import SharedAppInputBar from "@/sections/input/SharedAppInputBar";
import {
  addLoadedPublishedFiles,
  type ChatLoad,
  NO_LOADED_PUBLISHED_FILES,
  startChatLoad,
} from "@/lib/chat/publishedFiles";
import { useOpenArtifactFromUrl, usePublishedFiles } from "@/lib/chat/hooks";
import { fetchSettledChatSession } from "@/lib/chat/sessionReadiness";
import { ToolRequestDeciderContext } from "@/lib/chat/toolApprovals";
import { PANEL_TOGGLE_ROOM } from "@/lib/outputPanel/layout";
import { ChatRightPanel } from "@/sections/chat/ChatRightPanel";
import {
  INITIAL_RIGHT_PANEL,
  RIGHT_PANEL_FILES_TAB,
  openCardFileAction,
  rightPanelReducer,
  showsFiles,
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
  const locale = useLocale();
  const [presentingDocument, setPresentingDocument] =
    useState<MinimalOnyxDocument | null>(null);
  const previewModal = useCreateModal();
  const presentDocument = (document: MinimalOnyxDocument) => {
    setPresentingDocument(document);
    previewModal.toggle(true);
  };
  // The page keeps the panel's state: a shared chat has no chat store entry
  const [rightPanel, dispatchRightPanel] = useReducer(
    rightPanelReducer,
    INITIAL_RIGHT_PANEL
  );

  // A shared chat has no live publishes: its load's list, or without one
  // its packets, gives the files. A reload's page of this chat gives a newer
  // list.
  const [reloaded, setReloaded] = useState<{
    page: BackendChatSession;
    chatLoad: ChatLoad;
  } | null>(null);
  const sharedMessageTree = useMemo(
    () =>
      chatSession &&
      processRawChatHistory(chatSession.messages, chatSession.packets),
    [chatSession]
  );
  const chat = useMemo(() => {
    if (!chatSession || !sharedMessageTree) return null;
    // The server rendered the first page: sequence 0
    const loaded = addLoadedPublishedFiles(
      NO_LOADED_PUBLISHED_FILES,
      chatSession,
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
  }, [chatSession, sharedMessageTree, reloaded]);
  const publishedFiles = usePublishedFiles(chat);
  const sessionId = chatSession?.chat_session_id ?? null;
  const reloadFiles = useCallback(async () => {
    if (sessionId === null) return;
    // No live publish adds packet files to a shared chat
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
  // The server loaded the chat with the page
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
  const messages = getLatestMessageChain(messageTree);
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
  return (
    <ToolRequestDeciderContext.Provider value={false}>
      <PublishedFilesPanelContext.Provider value={filesPanel}>
        <previewModal.Provider>
          {presentingDocument && (
            <PreviewModal
              presentingDocument={presentingDocument}
              onClose={() => previewModal.toggle(false)}
            />
          )}
        </previewModal.Provider>

        {/* Always mounted, so a reply card opens its file whatever the Files
          list holds. A shared chat has no Sources view. */}
        <RootLayout.RightPanel>
          <ChatRightPanel
            sessionId={chatSession.chat_session_id}
            open={showsFiles(rightPanel)}
            state={rightPanel}
            dispatch={dispatchRightPanel}
            files={publishedFiles}
            sources={null}
            hasSources={false}
            reloadFiles={reloadFiles}
          />
        </RootLayout.RightPanel>

        <Section
          justifyContent="start"
          alignItems="stretch"
          gap={0}
          className="overflow-hidden"
        >
          <Section
            justifyContent="start"
            height="auto"
            gap={0}
            className="flex-1 overflow-y-auto"
          >
            {/* The end padding keeps the text clear of the panel toggle */}
            <div
              className="sticky top-0 z-10 w-full bg-background-tint-01 ps-8 py-4"
              style={{ paddingInlineEnd: `max(2rem, ${PANEL_TOGGLE_ROOM})` }}
            >
              <Section
                flexDirection="row"
                justifyContent="between"
                height="fit"
                gap={0}
              >
                <Text as="p" font="heading-headline" color="text-04">
                  {chatSession.description || t("header.untitledChat.title")}
                </Text>
                <Section
                  flexDirection="row"
                  width="fit"
                  height="fit"
                  alignItems="center"
                  gap={2}
                >
                  <Section alignItems="end" gap={0} width="fit" height="fit">
                    <Text as="p" font="secondary-body" color="text-03">
                      {t("header.sharedOn.text", {
                        date: humanReadableFormat(
                          chatSession.time_created,
                          locale
                        ),
                      })}
                    </Text>
                    {chatSession.owner_name && (
                      <Text as="p" font="secondary-body" color="text-03">
                        {t("header.owner.text", {
                          name: chatSession.owner_name,
                        })}
                      </Text>
                    )}
                  </Section>
                </Section>
              </Section>
            </div>

            {isMounted ? (
              <Section justifyContent="start" height="auto" gap={0}>
                {messages.map((message, i) => {
                  if (message.type === "user") {
                    const multiModelResponses = getMultiModelResponses(
                      message,
                      messageTree,
                      modelProviderLookup
                    );
                    return (
                      <Section
                        key={message.messageId}
                        justifyContent="start"
                        height="auto"
                        gap={0}
                      >
                        <div className="w-[min(50rem,100%)]">
                          <HumanMessage
                            content={message.message}
                            files={message.files}
                            nodeId={message.nodeId}
                          />
                        </div>
                        {/* Multi-model turns render every response side-by-side,
                          full width, mirroring the author's comparison. */}
                        {multiModelResponses && (
                          <div className="w-full px-4 pt-12">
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
                      </Section>
                    );
                  }

                  // The follow-up continues the turn, as T3 Code shows it
                  if (message.type === "agent_results") return null;

                  // Non-user (assistant or error): skip the single child the
                  // chain surfaced when its parent is a multi-model turn. The
                  // panels already render every response, including failures.
                  const previousMessage = i !== 0 ? messages[i - 1] : null;
                  if (
                    previousMessage?.type === "user" &&
                    getMultiModelResponses(
                      previousMessage,
                      messageTree,
                      modelProviderLookup
                    )
                  ) {
                    return null;
                  }

                  if (
                    message.type === "assistant" ||
                    message.type === "error"
                  ) {
                    return (
                      <div
                        key={message.messageId}
                        className="w-[min(50rem,100%)]"
                      >
                        {(message.type !== "error" ||
                          message.packets.length > 0) && (
                          <AgentMessage
                            rawPackets={message.packets}
                            chatState={{
                              agent: persona,
                              docs: message.documents,
                              citations: message.citations,
                              setPresentingDocument: presentDocument,
                              // Shared payload carries the model as `modelDisplayName`,
                              // not `overridden_model`. Surface it in the read-only footer.
                              overriddenModel:
                                message.modelDisplayName ?? undefined,
                              overriddenModelProvider: message.modelDisplayName
                                ? modelProviderLookup.get(
                                    message.modelDisplayName
                                  )
                                : undefined,
                            }}
                            nodeId={message.nodeId}
                            llmManager={null}
                            otherMessagesCanSwitchTo={undefined}
                            onMessageSelection={undefined}
                            // A turn's actions show once, under its last answer
                            hideFooter={
                              message.type === "error" ||
                              messages[i + 1]?.type === "agent_results"
                            }
                            alwaysShowFooter={i === messages.length - 1}
                            disableTTS={message.type === "error"}
                          />
                        )}
                        {message.type === "error" && (
                          <ErrorBanner
                            error={message.errorMessage ?? ""}
                            errorCode={message.errorCode ?? undefined}
                            isRetryable={message.isRetryable}
                            details={message.errorDetails ?? undefined}
                          />
                        )}
                      </div>
                    );
                  }

                  return null;
                })}
              </Section>
            ) : (
              <Section
                justifyContent="start"
                height="auto"
                gap={0}
                padding={4}
                className="flex-1 min-h-0"
              >
                <ChatHistoryLoader className="max-w-200" />
              </Section>
            )}
          </Section>

          <div className="w-full max-w-200 mx-auto px-4 pb-4">
            <SharedAppInputBar />
          </div>
        </Section>
      </PublishedFilesPanelContext.Provider>
    </ToolRequestDeciderContext.Provider>
  );
}
