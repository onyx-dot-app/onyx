import { ScrollView, StyleSheet, View } from "react-native";
import Animated, {
  FadeIn,
  FadeOut,
  LinearTransition,
} from "react-native-reanimated";
import { router, useGlobalSearchParams, usePathname } from "expo-router";

import { useAgents } from "@/api/chat/agents";
import { useProjectDetails } from "@/api/chat/projects";
import { useChatSessions } from "@/api/chat/sessions";
import { ChatEmptyState } from "@/components/chat/ChatEmptyState";
import { ChatScreen } from "@/components/chat/ChatScreen";
import { UNNAMED_CHAT } from "@/components/chat/ChatSessionList";
import { InputBar } from "@/components/chat/InputBar";
import { MessageList } from "@/components/chat/MessageList";
import { ProjectChatSessionList } from "@/components/chat/ProjectChatSessionList";
import { ProjectContextPanel } from "@/components/chat/ProjectContextPanel";
import { DEFAULT_AGENT_ID } from "@/chat/agents";
import { deriveFocus, type ChatFocus } from "@/chat/chatFocus";
import { useChatController } from "@/hooks/useChatController";
import { useChatSessionController } from "@/hooks/useChatSessionController";
import { useLiveAgent } from "@/hooks/useLiveAgent";
import { useComposerDraft } from "@/hooks/useComposerDraft";
import {
  ComposerToolsProvider,
  useComposerToolsState,
} from "@/state/ComposerToolsProvider";

const TRANSITION_MS = 150;

export function ChatSurface() {
  const pathname = usePathname();
  const focus = deriveFocus(pathname);
  if (!focus) return null;
  return (
    <View style={StyleSheet.absoluteFill}>
      <ChatSurfaceContent focus={focus} />
    </View>
  );
}

function ChatSurfaceContent({ focus }: { focus: ChatFocus }) {
  const sessionId = focus.kind === "chat" ? focus.sessionId : null;
  const projectId = focus.kind === "project" ? focus.projectId : null;
  const isProject = focus.kind === "project";

  const { sessions } = useChatSessions();
  const { agents } = useAgents();
  const { agentId: agentIdParam } = useGlobalSearchParams<{
    agentId?: string;
  }>();

  const session = sessionId
    ? sessions.find((chatSession) => chatSession.id === sessionId)
    : undefined;

  const parsedAgentId = agentIdParam != null ? Number(agentIdParam) : NaN;
  const selectedAgentId =
    Number.isInteger(parsedAgentId) && parsedAgentId >= 0
      ? parsedAgentId
      : null;
  const creationAgent = useLiveAgent(selectedAgentId, null);
  const personaId = isProject
    ? DEFAULT_AGENT_ID
    : (creationAgent?.id ?? selectedAgentId ?? DEFAULT_AGENT_ID);

  const {
    messages,
    chatState,
    submit,
    stop,
    answersQuestions,
    isHydrating,
    conversationPersonaId,
  } = useChatController(sessionId, personaId, projectId);

  const liveAgent = useLiveAgent(
    selectedAgentId,
    session?.persona_id ?? conversationPersonaId,
  );
  const isDefaultAgent =
    (liveAgent?.id ?? selectedAgentId ?? DEFAULT_AGENT_ID) === DEFAULT_AGENT_ID;
  useChatSessionController(sessionId);

  const draft = useComposerDraft(`${sessionId ?? "new"}:${projectId ?? ""}`);

  const conversationPersonaKnown =
    session?.persona_id != null || conversationPersonaId != null;
  const conversationAgent =
    sessionId == null || conversationPersonaKnown ? liveAgent : null;
  // Project chats are always created with the default persona (see `personaId` above), so the tool
  // controls must describe that persona — not whichever agent the sidebar happens to have selected.
  // The selected tool must belong to the same agent used for the request.
  const composerAgent = isProject
    ? (agents.find((candidate) => candidate.id === personaId) ?? null)
    : conversationAgent;
  const composerTools = useComposerToolsState({
    chatSessionId: sessionId,
    agent: composerAgent,
    isProjectWorkflow: isProject,
    projectId,
  });

  const { data: details, isLoading } = useProjectDetails(projectId);
  const chats = details?.project?.chat_sessions ?? [];

  const title = isProject
    ? details?.project?.name
    : sessionId
      ? session?.name && session.name.trim()
        ? session.name
        : UNNAMED_CHAT
      : undefined;

  const sendWithAttachments = (message?: string) => {
    if (draft.hasBlockingFiles || !composerTools.toolOptionsReady) return;
    const clearDraft =
      message == null ? draft.consume : draft.consumeAttachments;
    // Captured before the create await: picking a different agent while it is in flight must not
    // change what this session is recorded as running on.
    const sentWithAgent = composerAgent;
    submit(
      message ?? draft.text,
      draft.descriptors,
      clearDraft,
      composerTools.resolveToolOptions(),
      () => composerTools.notePendingSend(sentWithAgent),
    );
  };

  const composer = (
    <Animated.View layout={LinearTransition.duration(TRANSITION_MS)}>
      <InputBar
        value={draft.text}
        onChangeText={draft.setText}
        onSend={() => sendWithAttachments()}
        onStop={stop}
        chatState={chatState}
        attachments={draft}
        answersQuestions={answersQuestions}
        toolsReady={composerTools.toolOptionsReady}
        toolsFailed={composerTools.toolOptionsFailed}
        onRetryTools={composerTools.retryToolOptions}
      />
    </Animated.View>
  );

  const below = isProject ? (
    <Animated.View
      key="project-chats"
      entering={FadeIn.duration(TRANSITION_MS)}
      exiting={FadeOut.duration(TRANSITION_MS)}
      className="flex-1"
    >
      <ScrollView keyboardShouldPersistTaps="handled">
        <View className="px-24 pb-24 pt-8">
          <ProjectChatSessionList
            chats={chats}
            agents={agents}
            personaIdToFeatured={
              details?.persona_id_to_is_featured ?? undefined
            }
            isLoading={isLoading && !details}
            onSelect={(id) =>
              router.navigate({ pathname: "/chat/[id]", params: { id } })
            }
          />
        </View>
      </ScrollView>
    </Animated.View>
  ) : undefined;

  return (
    <ComposerToolsProvider value={composerTools}>
      <ChatScreen title={title} input={composer} below={below}>
        {isProject ? (
          <Animated.View
            key="project-context"
            entering={FadeIn.duration(TRANSITION_MS)}
            exiting={FadeOut.duration(TRANSITION_MS)}
            className="max-h-[50%]"
          >
            <ScrollView keyboardShouldPersistTaps="handled">
              <View className="gap-24 px-24 pb-8 pt-8">
                <ProjectContextPanel
                  projectId={projectId}
                  details={details}
                  isLoading={isLoading}
                />
              </View>
            </ScrollView>
          </Animated.View>
        ) : messages.length === 0 && !isHydrating ? (
          <Animated.View
            key="empty"
            entering={FadeIn.duration(TRANSITION_MS)}
            exiting={FadeOut.duration(TRANSITION_MS)}
            className="flex-1"
          >
            <ChatEmptyState
              agent={liveAgent}
              isDefaultAgent={isDefaultAgent}
              onStarterSelect={sendWithAttachments}
            />
          </Animated.View>
        ) : (
          <Animated.View
            key="messages"
            entering={FadeIn.duration(TRANSITION_MS)}
            exiting={FadeOut.duration(TRANSITION_MS)}
            className="flex-1"
          >
            <MessageList
              key={sessionId ?? "new"}
              messages={messages}
              agent={liveAgent}
            />
          </Animated.View>
        )}
      </ChatScreen>
    </ComposerToolsProvider>
  );
}
