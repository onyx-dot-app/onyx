import { BackendChatSession } from "@/app/app/types";
import { PacketType, UserMessage } from "@/app/app/services/streamingModels";
import { UNNAMED_CHAT } from "@/lib/constants";
import { downloadFile } from "@/lib/download";
import type { RecordedMention } from "@/lib/chat/types";
import {
  mentionedAgent,
  mentionResponseParts,
  type MentionResponsePart,
} from "@/lib/timeline/chat/renderers/agent/mentionAnswers";

export type ChatExportFormat = "text" | "markdown";

// Only user/assistant turns carry conversational content worth exporting;
// system, tool-call, and reminder messages are internal plumbing.
const EXPORTABLE_MESSAGE_TYPES = new Set(["user", "assistant"]);

const UNKNOWN_AGENT = "Agent";
const STOPPED_NOTICE = "Stopped before the answer was complete.";

/** A message's heading. An answer shows under its agent's name, as the chat
 * shows it; without a saved name it is "Assistant". */
function roleLabel(messageType: string, agentName?: string | null): string {
  if (messageType === "user") return "User";
  if (messageType === "assistant") return agentName || "Assistant";
  return messageType;
}

interface TranscriptEntry {
  role: string;
  text: string;
}

function partEntry(
  part: MentionResponsePart,
  questionMentions: RecordedMention[] | undefined,
  chatAgentName: string | null | undefined
): TranscriptEntry {
  if (part.kind === "own") {
    return { role: roleLabel("assistant", chatAgentName), text: part.text };
  }
  const role =
    mentionedAgent(part.agentId, questionMentions, [])?.name || UNKNOWN_AGENT;
  // As the chat shows it: a failed or a stopped agent keeps its heading,
  // with a notice under the text that it wrote.
  const notice = part.failed
    ? `${role} could not finish its answer.`
    : part.answered
      ? ""
      : STOPPED_NOTICE;
  return { role, text: [part.text, notice].filter(Boolean).join("\n\n") };
}

// Messages sent while a response ran join it as user_message packets, as the
// chat shows them. They come before its answer, which the last step writes.
// In a response that names agents with `@`, each agent's answer, under its
// own name, the input and the chat agent's text keep their turn order.
function transcriptEntries(session: BackendChatSession): TranscriptEntry[] {
  let responseIndex = 0;
  // Each answer's own question names its agents, also on another branch.
  const mentionsByQuestion = new Map<number, RecordedMention[]>(
    session.messages.flatMap((message) =>
      message.message_type === "user"
        ? [[message.message_id, message.mentions ?? []] as const]
        : []
    )
  );
  return session.messages.flatMap((message) => {
    const entries: TranscriptEntry[] = [];
    if (message.message_type === "assistant") {
      const questionMentions =
        message.parent_message === null
          ? undefined
          : mentionsByQuestion.get(message.parent_message);
      const packets = session.packets[responseIndex] ?? [];
      responseIndex++;
      // Input that the user sent during the response, at its turn.
      const inputs = packets.flatMap((packet) => {
        if (packet.obj.type !== PacketType.USER_MESSAGE) return [];
        // SAFETY: the type check above makes this a user_message packet.
        const text = (packet.obj as UserMessage).message.trim();
        return text
          ? [
              {
                turnIndex: packet.placement.turn_index,
                role: roleLabel("user"),
                text,
              },
            ]
          : [];
      });
      const parts = mentionResponseParts(packets);
      if (!parts) {
        entries.push(...inputs.map(({ role, text }) => ({ role, text })));
      } else {
        const ordered = [
          ...inputs,
          ...parts.map((part) => ({
            turnIndex: part.turnIndex,
            ...partEntry(part, questionMentions, message.persona_name),
          })),
        ]
          // Stable: the chat shows input at a turn before that turn's text.
          .sort((a, b) => a.turnIndex - b.turnIndex);
        for (const { role, text } of ordered) {
          if (text) entries.push({ role, text });
        }
        return entries;
      }
    }
    const text = message.message.trim();
    if (EXPORTABLE_MESSAGE_TYPES.has(message.message_type) && text) {
      entries.push({
        role: roleLabel(message.message_type, message.persona_name),
        text,
      });
    }
    return entries;
  });
}

function chatSessionToText(session: BackendChatSession, title: string): string {
  const blocks = transcriptEntries(session).map(
    (entry) => `${entry.role}:\n${entry.text}`
  );
  return [title, ...blocks].join("\n\n") + "\n";
}

function chatSessionToMarkdown(
  session: BackendChatSession,
  title: string
): string {
  const blocks = transcriptEntries(session).map(
    (entry) => `## ${entry.role}\n\n${entry.text}`
  );
  return [`# ${title}`, ...blocks].join("\n\n") + "\n";
}

// Collapse anything that isn't filename-safe so the download lands cleanly
// across operating systems.
function sanitizeFilename(name: string): string {
  const trimmed = name.trim() || UNNAMED_CHAT;
  return trimmed
    .replace(/[^a-z0-9-_ ]/gi, "_")
    .replace(/\s+/g, "_")
    .slice(0, 100);
}

/**
 * Fetch a chat session's full message history and trigger a browser download
 * of its transcript as either plain text or markdown.
 */
export async function exportChatSession(
  chatSessionId: string,
  chatName: string,
  format: ChatExportFormat,
  // A reader of a shared chat reads its shared copy.
  shared = false
): Promise<void> {
  const response = await fetch(
    `/api/chat/get-chat-session/${chatSessionId}${shared ? "?is_shared=True" : ""}`
  );
  if (!response.ok) {
    throw new Error(`Failed to fetch chat session: ${response.status}`);
  }
  const session: BackendChatSession = await response.json();

  const title = chatName.trim() || UNNAMED_CHAT;
  const base = sanitizeFilename(chatName);

  if (format === "markdown") {
    downloadFile(`${base}.md`, {
      content: chatSessionToMarkdown(session, title),
      mimeType: "text/markdown",
    });
  } else {
    downloadFile(`${base}.txt`, {
      content: chatSessionToText(session, title),
      mimeType: "text/plain",
    });
  }
}
