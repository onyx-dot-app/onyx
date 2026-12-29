/**
 * The documents that the model writes in the open chat, while their text
 * streams: a `library_write` call shows its text in the right panel before
 * the Library file exists. Kept outside the chat store, so each streamed
 * report renders only the draft's tab.
 */

import { createContext, useContext, useEffect, useRef } from "react";
import {
  LIBRARY_WRITE_TOOL_TYPE,
  PacketType,
  type PublishFilesEnd,
  type PublishFilesStart,
  type PublishFilesToolPacket,
} from "@/app/app/services/streamingModels";
import type { PublishedFilesPanel } from "@/lib/chat/filesPanel";

/** The node of the chat message whose cards render inside. Packet places
 * restart in each message, so a draft id holds the message too. */
export const DocumentDraftMessageContext = createContext<number | null>(null);

// The node under which this page first showed each response, by message ID
const firstNodes = new Map<number, number>();

/**
 * The node ID that names a message's drafts: the one the message first showed
 * under. A saved page gives a live message its database ID as its node, and
 * the draft's tab must still settle.
 */
export function documentDraftNodeId(
  nodeId: number,
  messageId: number | undefined
): number {
  if (messageId === undefined) return nodeId;
  const first = firstNodes.get(messageId);
  if (first !== undefined) return first;
  if (nodeId !== messageId) firstNodes.set(messageId, nodeId);
  return nodeId;
}

export interface DocumentDraft {
  name: string;
  text: string;
}

const drafts = new Map<string, DocumentDraft>();
const listeners = new Set<() => void>();

function notify(): void {
  for (const listener of listeners) listener();
}

export function setDocumentDraft(id: string, draft: DocumentDraft): void {
  const current = drafts.get(id);
  if (current?.name === draft.name && current.text === draft.text) return;
  drafts.set(id, draft);
  notify();
}

export function dropDocumentDraft(id: string): void {
  if (drafts.delete(id)) notify();
}

export function getDocumentDraft(id: string): DocumentDraft | undefined {
  return drafts.get(id);
}

export function subscribeDocumentDrafts(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** The arguments of a document write, as far as they streamed. */
export interface StreamedDocument {
  name: string;
  title: string;
  file: string;
  content: string;
}

/** What a publish card's packets give so far. */
export interface PublishCall {
  start: PublishFilesStart | null;
  end: PublishFilesEnd | null;
  written: StreamedDocument | null;
}

interface ReadPackets {
  count: number;
  call: PublishCall;
}

const NO_CALL: PublishCall = { start: null, end: null, written: null };

function readPacket(
  call: PublishCall,
  { obj }: PublishFilesToolPacket
): PublishCall {
  if (obj.type === PacketType.PUBLISH_FILES_START)
    return { ...call, start: obj };
  if (obj.type === PacketType.PUBLISH_FILES_END) return { ...call, end: obj };
  if (
    obj.type !== PacketType.TOOL_CALL_ARGUMENT_DELTA ||
    obj.tool_type !== LIBRARY_WRITE_TOOL_TYPE
  )
    return call;
  const written = call.written ?? {
    name: "",
    title: "",
    file: "",
    content: "",
  };
  const text = (key: keyof StreamedDocument) => {
    const value = obj.argument_deltas[key];
    return typeof value === "string" ? value : "";
  };
  return {
    ...call,
    written: {
      name: written.name + text("name"),
      title: written.title + text("title"),
      file: written.file + text("file"),
      content: written.content + text("content"),
    },
  };
}

// Each call's read so far, by its first packet.
const reads = new WeakMap<PublishFilesToolPacket, ReadPackets>();

/**
 * The start, the end and the streamed document of a publish card. A call's
 * packets only grow, so a read continues from the packets that the last read
 * of the same call saw.
 */
export function readPublishCall(
  packets: PublishFilesToolPacket[]
): PublishCall {
  const first = packets[0];
  if (first === undefined) return NO_CALL;
  const known = reads.get(first);
  const from =
    known !== undefined && known.count <= packets.length ? known : null;
  let call = from?.call ?? NO_CALL;
  for (let index = from?.count ?? 0; index < packets.length; index++) {
    call = readPacket(call, packets[index]!);
  }
  reads.set(first, { count: packets.length, call });
  return call;
}

// The turns, by chat and message, whose first file took the panel's focus
const focusedTurns = new Set<string>();

/**
 * A live turn's files come to the panel: a document write shows its text
 * while it streams; when the call ends, the saved file takes the draft's
 * tab, and a call that saved no file (no new version, a failure, a Stop)
 * closes it. A publish shows its file when it ends. Only the turn's first
 * file opens the panel and shows; later files only add their tabs, so the
 * panel does not jump, and a panel that the user closed stays closed. A
 * saved chat opens nothing. The message keeps one of these per call
 * (TurnFilesInPanel), whether or not the timeline shows the call's card.
 */
export function useDocumentDraftInPanel(
  panel: PublishedFilesPanel | null,
  packets: PublishFilesToolPacket[],
  { written, end }: PublishCall,
  ended: boolean,
  saved: boolean
) {
  const messageNodeId = useContext(DocumentDraftMessageContext);
  const firstPlacement = packets[0]?.placement;
  const draftId = `${panel?.chatId ?? ""}:${messageNodeId ?? ""}:${
    firstPlacement?.turn_index ?? 0
  }:${firstPlacement?.tab_index ?? 0}:${firstPlacement?.sub_turn_index ?? ""}`;
  // null: this card has not shown the draft, though an earlier mount can have.
  const draftShown = useRef<boolean | null>(null);
  const turn = `${panel?.chatId ?? ""}:${messageNodeId ?? ""}`;
  const showDraft = panel?.showDraft;
  const settleDraft = panel?.settleDraft;
  useEffect(() => {
    if (ended || written === null || !showDraft) return;
    const name = written.name.trim() || written.title.trim() || null;
    const fileId = written.file.trim() || null;
    if (name === null && fileId === null) return;
    // The tab opens once: the name or file ID is whole when the text starts.
    if (!written.content) return;
    setDocumentDraft(draftId, { name: name ?? "", text: written.content });
    if (draftShown.current !== null) return;
    const focus = !focusedTurns.has(turn);
    draftShown.current = showDraft({ id: draftId, name, fileId, focus });
    if (draftShown.current && focus) focusedTurns.add(turn);
  }, [ended, written, showDraft, draftId, turn]);
  // A document write saves one file; a publish can save more.
  const savedFiles = end?.files;
  const savedFile = savedFiles?.[0] ?? null;
  const savedShown = useRef(false);
  const openFile = panel?.openFile;
  const addFile = panel?.addFile;
  useEffect(() => {
    if (!ended) return;
    dropDocumentDraft(draftId);
    const shown = draftShown.current;
    draftShown.current = false;
    if (shown !== false) settleDraft?.(draftId, savedFile);
    if (shown) return;
    // A publish, a short document that streams and saves in one render, and
    // a new version of a file that the panel cannot name show no draft: a
    // live turn then opens the saved file.
    if (
      saved ||
      savedShown.current ||
      savedFile === null ||
      !showDraft ||
      !openFile
    )
      return;
    savedShown.current = true;
    if (focusedTurns.has(turn)) {
      addFile?.(savedFile);
    } else {
      focusedTurns.add(turn);
      openFile(savedFile);
    }
    for (const file of savedFiles?.slice(1) ?? []) addFile?.(file);
  }, [
    ended,
    savedFile,
    savedFiles,
    settleDraft,
    draftId,
    saved,
    showDraft,
    openFile,
    addFile,
    turn,
  ]);
}
