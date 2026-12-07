import { Message } from "@/app/app/types";
import { MultiModelResponse } from "@/lib/timeline/chat/message/types";

export function messageModelName(msg: Message): string | null {
  if (msg.type !== "assistant" && msg.type !== "error") return null;
  return msg.overridden_model || msg.modelDisplayName || null;
}

export function getMultiModelChildren(
  userMessage: Message,
  messageTree: Map<number, Message>
): Message[] | null {
  const childIds = userMessage.childrenNodeIds ?? [];
  if (childIds.length < 2) return null;

  const multiModelChildren = childIds
    .map((id) => messageTree.get(id))
    .filter(
      (msg): msg is Message =>
        msg !== undefined &&
        (msg.type === "assistant" || msg.type === "error") &&
        Boolean(msg.modelDisplayName || msg.overridden_model)
    );
  return multiModelChildren.length >= 2 ? multiModelChildren : null;
}

export function getMultiModelLabel(
  msg: Message,
  modelProviderLookup: Map<string, string>
): Pick<MultiModelResponse, "provider" | "modelName" | "displayName"> {
  const modelVersion = msg.overridden_model || msg.modelDisplayName || "Model";
  return {
    provider: modelProviderLookup.get(modelVersion) ?? "",
    modelName: modelVersion,
    displayName: msg.modelDisplayName || modelVersion,
  };
}

export function getMultiModelResponses(
  userMessage: Message,
  messageTree: Map<number, Message>,
  modelProviderLookup: Map<string, string>
): MultiModelResponse[] | null {
  const multiModelChildren = getMultiModelChildren(userMessage, messageTree);
  if (!multiModelChildren) return null;

  return multiModelChildren.map((msg, idx): MultiModelResponse => {
    const isError = msg.type === "error";
    return {
      modelIndex: idx,
      ...getMultiModelLabel(msg, modelProviderLookup),
      packets: msg.packets || [],
      timeSent: msg.timeSent,
      packetCount: msg.packetCount || msg.packets?.length || 0,
      nodeId: msg.nodeId,
      messageId: msg.messageId,
      currentFeedback: msg.currentFeedback,
      isGenerating: msg.is_generating || false,
      errorMessage: isError ? msg.errorMessage : null,
      errorCode: isError ? msg.errorCode : null,
      isRetryable: isError ? msg.isRetryable : undefined,
      errorStackTrace: isError ? msg.stackTrace : null,
      errorDetails: isError ? msg.errorDetails : null,
    };
  });
}

export interface UnresolvedMultiModelTurn {
  userMessage: Message;
  responses: Message[];
}

export function getUnresolvedMultiModelTurn(
  chain: Message[],
  messageTree: Map<number, Message>
): UnresolvedMultiModelTurn | null {
  const parentNodeId = chain.at(-1)?.parentNodeId;
  const userMessage =
    parentNodeId == null ? undefined : messageTree.get(parentNodeId);
  if (userMessage?.type !== "user" || userMessage.preferredResponseId != null)
    return null;
  const responses = getMultiModelChildren(userMessage, messageTree);
  return responses ? { userMessage, responses } : null;
}

function findPriorPreferredModel(
  chain: Message[],
  messageTree: Map<number, Message>,
  excludeNodeId: number
): string | null {
  const priorUserMsg = [...chain]
    .reverse()
    .find(
      (m) =>
        m.type === "user" &&
        m.nodeId !== excludeNodeId &&
        m.preferredResponseId != null
    );
  if (!priorUserMsg) return null;
  const priorPreferred = (priorUserMsg.childrenNodeIds ?? [])
    .map((id) => messageTree.get(id))
    .find((child) => child?.messageId === priorUserMsg.preferredResponseId);
  return (
    priorPreferred?.overridden_model || priorPreferred?.modelDisplayName || null
  );
}

const mostVisibleResponseByTurn = new Map<number, number>();

export function setMostVisibleResponseId(
  userNodeId: number,
  responseMessageId: number | null
): void {
  if (responseMessageId == null) {
    mostVisibleResponseByTurn.delete(userNodeId);
  } else {
    mostVisibleResponseByTurn.set(userNodeId, responseMessageId);
  }
}

export function getMostVisibleResponseId(userNodeId: number): number | null {
  return mostVisibleResponseByTurn.get(userNodeId) ?? null;
}

export function chooseImplicitPreferred(
  chain: Message[],
  messageTree: Map<number, Message>,
  turn: UnresolvedMultiModelTurn,
  visibleResponseId: number | null = null
): Message | null {
  const candidates = turn.responses.filter(
    (r) => r.type === "assistant" && r.messageId != null
  );
  if (visibleResponseId != null) {
    const visible = candidates.find((r) => r.messageId === visibleResponseId);
    if (visible) return visible;
  }
  const priorModel = findPriorPreferredModel(
    chain,
    messageTree,
    turn.userMessage.nodeId
  );
  const match = priorModel
    ? candidates.find(
        (r) => (r.overridden_model || r.modelDisplayName) === priorModel
      )
    : undefined;
  return match ?? candidates.at(-1) ?? null;
}

export function applyPreferredResponse(
  tree: Map<number, Message>,
  userNodeId: number,
  response: Pick<Message, "messageId" | "nodeId"> | null
): Map<number, Message> | null {
  const userMsg = tree.get(userNodeId);
  if (!userMsg) return null;
  const updated = new Map(tree);
  updated.set(
    userNodeId,
    response
      ? {
          ...userMsg,
          preferredResponseId: response.messageId,
          latestChildNodeId: response.nodeId,
        }
      : { ...userMsg, preferredResponseId: undefined }
  );
  return updated;
}
