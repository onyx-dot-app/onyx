import { BackendMessage, Message, MessageType } from "./interfaces";
import { MessageTreeState } from "./messageTree";
import { Packet } from "./streamingModels";

export function processRawChatHistory(
  rawMessages: BackendMessage[],
  packets: Packet[][],
): MessageTreeState {
  const messages: MessageTreeState = new Map();
  const parentMessageChildrenMap: Map<number, number[]> = new Map();

  let agentMessageInd = 0;

  rawMessages.forEach((messageInfo) => {
    const isAssistant = messageInfo.message_type === "assistant";
    const packetsForMessage = isAssistant
      ? packets[agentMessageInd]
      : undefined;
    if (isAssistant) {
      agentMessageInd++;
    }

    const message: Message = {
      nodeId: messageInfo.message_id,
      messageId: messageInfo.message_id,
      responseStatus: messageInfo.response_status,
      message: messageInfo.error ?? messageInfo.message,
      type: messageInfo.error
        ? "error"
        : (messageInfo.message_type as MessageType),
      files: messageInfo.files,
      parentNodeId: messageInfo.parent_message,
      childrenNodeIds: [],
      latestChildNodeId: messageInfo.latest_child_message,
      packets: packetsForMessage || [],
      processingDurationSeconds: messageInfo.processing_duration_seconds,
    };

    messages.set(messageInfo.message_id, message);

    if (messageInfo.parent_message !== null) {
      if (!parentMessageChildrenMap.has(messageInfo.parent_message)) {
        parentMessageChildrenMap.set(messageInfo.parent_message, []);
      }
      parentMessageChildrenMap
        .get(messageInfo.parent_message)!
        .push(messageInfo.message_id);
    }
  });

  parentMessageChildrenMap.forEach((childrenIds, parentId) => {
    childrenIds.sort((a, b) => a - b);
    const parentMessage = messages.get(parentId);
    if (parentMessage) {
      parentMessage.childrenNodeIds = childrenIds;
    }
  });

  return messages;
}
