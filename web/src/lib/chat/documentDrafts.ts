/**
 * The documents that the model writes in the open chat, while their text
 * streams: a `library_write` call shows its text in the right panel before
 * the Library file exists. Kept outside the chat store, so each streamed
 * report renders only the draft's tab.
 */

import { useEffect, useRef } from "react";
import {
  LIBRARY_WRITE_TOOL_TYPE,
  PacketType,
  type PublishFilesEnd,
  type PublishFilesStart,
  type PublishFilesToolPacket,
} from "@/app/app/services/streamingModels";
import type { PublishedFilesPanel } from "@/lib/chat/filesPanel";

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

/**
 * A live document write shows its text in the panel while it streams; when
 * the call ends, the saved file takes the draft's tab, and a call that saved
 * no file (no new version, a failure, a Stop) closes it. A saved chat opens
 * nothing. The text goes when the card unmounts: a card that mounts again
 * reads it from its packets.
 */
export function useDocumentDraftInPanel(
  panel: PublishedFilesPanel | null,
  packets: PublishFilesToolPacket[],
  { written, end }: PublishCall,
  ended: boolean,
  stopPacketSeen: boolean
) {
  const firstPlacement = packets[0]?.placement;
  const draftId = `${panel?.chatId ?? ""}:${firstPlacement?.turn_index ?? 0}:${
    firstPlacement?.tab_index ?? 0
  }:${firstPlacement?.sub_turn_index ?? ""}`;
  // null: this card has not shown the draft, though an earlier mount can have.
  const draftShown = useRef<boolean | null>(null);
  const showDraft = panel?.showDraft;
  const settleDraft = panel?.settleDraft;
  useEffect(() => {
    if (ended || written === null || !showDraft) return;
    const name = written.name.trim() || written.title.trim() || null;
    const fileId = written.file.trim() || null;
    if (name === null && fileId === null) return;
    setDocumentDraft(draftId, { name: name ?? "", text: written.content });
    if (draftShown.current === null)
      draftShown.current = showDraft({ id: draftId, name, fileId });
  }, [ended, written, showDraft, draftId]);
  const savedFile = end?.files[0] ?? null;
  const savedShown = useRef(false);
  const openFile = panel?.openFile;
  useEffect(() => {
    if (!ended) return;
    dropDocumentDraft(draftId);
    const shown = draftShown.current;
    draftShown.current = false;
    if (shown !== false) settleDraft?.(draftId, savedFile);
    if (shown) return;
    // A short document can stream and save in one render, and a new version
    // of a file that the panel cannot name shows no draft: a live turn then
    // opens the saved file.
    if (
      stopPacketSeen ||
      savedShown.current ||
      savedFile === null ||
      !showDraft ||
      !openFile
    )
      return;
    savedShown.current = true;
    openFile(savedFile);
  }, [
    ended,
    savedFile,
    settleDraft,
    draftId,
    stopPacketSeen,
    showDraft,
    openFile,
  ]);
  useEffect(() => () => dropDocumentDraft(draftId), [draftId]);
}
