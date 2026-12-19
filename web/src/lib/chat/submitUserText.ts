import { withAgentMention } from "@/lib/chat/mentions";
import { useCallback, useEffect, useRef } from "react";
import type { ChatState } from "@/app/app/types";
import { useAnswerWithMessage, useWaitingQuestionIds } from "@/lib/chat/hooks";
import type {
  ChatSessionQueue,
  ComposedMessage,
  PendingChatMessage,
} from "@/lib/chat/types";
import type { LlmManager } from "@/lib/hooks";
import type { OnSubmitProps } from "@/hooks/useChatController";

/**
 * Where text that the user submits goes now: the answer to the agent's
 * waiting question, a new message, or the chat's queue while a response
 * runs.
 */
export type UserTextRoute = "answer" | "send" | "queue";

interface SubmitUserTextOptions {
  chatState: ChatState;
  queue: ChatSessionQueue;
  /** Several models answer each message; a queued message keeps one. */
  isMultiModelActive: boolean;
  llmManager: Pick<
    LlmManager,
    "currentLlm" | "hasTemperatureOverride" | "temperature"
  >;
}

export interface SubmitUserText {
  /** The route for text with or without files, or null when none takes it. */
  route: (hasFiles: boolean) => UserTextRoute | null;
  /**
   * Submits text without files on its route. `send` starts a new message.
   * Resolves to false when nothing took the text, so the caller keeps it.
   */
  submit: (
    composed: ComposedMessage,
    options: {
      delivery?: PendingChatMessage["delivery"];
      send?: (composed: ComposedMessage) => Promise<boolean>;
    }
  ) => Promise<boolean>;
}

/**
 * The one entry for text that the user submits, from the composer or from a
 * visual: it owns which route takes the text and submits it there. Each
 * caller handles its own input, such as the composer's draft.
 */
export function useSubmitUserText({
  chatState,
  queue,
  isMultiModelActive,
  llmManager: { currentLlm, hasTemperatureOverride, temperature },
}: SubmitUserTextOptions): SubmitUserText {
  const waitingQuestionIds = useWaitingQuestionIds();
  const answerWithMessage = useAnswerWithMessage();
  const responding = chatState === "loading" || chatState === "streaming";
  const queueTakes =
    responding &&
    queue.enabled &&
    !queue.busy &&
    !queue.needsResponseSelection &&
    !isMultiModelActive;
  const questionWaits = waitingQuestionIds.length > 0;

  // An answer and a queued message take no files.
  const route = useCallback(
    (hasFiles: boolean): UserTextRoute | null =>
      questionWaits
        ? hasFiles
          ? null
          : "answer"
        : chatState === "input"
          ? "send"
          : queueTakes && !hasFiles
            ? "queue"
            : null,
    [questionWaits, chatState, queueTakes]
  );

  const submit = useCallback<SubmitUserText["submit"]>(
    async (composed, { delivery = "queue", send }) => {
      switch (route(false)) {
        case "answer":
          return answerWithMessage(waitingQuestionIds, composed.message.trim());
        case "send":
          return send ? send(composed) : false;
        case "queue":
          return queue.submit(composed, delivery, {
            llmOverride: {
              model_provider: currentLlm.name,
              model_version: currentLlm.modelName,
              model_configuration_id: currentLlm.modelConfigurationId ?? null,
              temperature: hasTemperatureOverride ? temperature : undefined,
            },
          });
        default:
          return false;
      }
    },
    [
      route,
      answerWithMessage,
      waitingQuestionIds,
      queue,
      currentLlm,
      hasTemperatureOverride,
      temperature,
    ]
  );

  return { route, submit };
}

/**
 * The send that a chat page gives its visuals: a visual's message takes the
 * route that typed text takes, and leaves the composer as it is. The send is
 * stable, so visuals do not render again as the response streams.
 */
export function useWidgetSend({
  onSubmit,
  selectedModels,
  agentId,
  ...options
}: SubmitUserTextOptions & {
  onSubmit: (props: OnSubmitProps) => Promise<void>;
  /** The models of a multi-model send; undefined for one model. */
  selectedModels: OnSubmitProps["selectedModels"];
  /** The chip's agent, which a queued message names; a send names it itself. */
  agentId?: number;
}): (text: string) => Promise<boolean> {
  const userText = useSubmitUserText(options);
  const sendRef = useRef<(text: string) => Promise<boolean>>(async () => false);
  useEffect(() => {
    sendRef.current = (text) =>
      userText.submit(
        { message: text, mentions: withAgentMention([], agentId) },
        {
          send: (composed) =>
            new Promise<boolean>((resolve) => {
              void onSubmit({
                ...composed,
                mentions: [],
                currentMessageFiles: [],
                selectedModels,
                returnTo: () => resolve(false),
              }).then(
                // A send that gave its text back resolved false already.
                () => resolve(true),
                () => resolve(false)
              );
            }),
        }
      );
  });
  return useCallback((text: string) => sendRef.current(text), []);
}
