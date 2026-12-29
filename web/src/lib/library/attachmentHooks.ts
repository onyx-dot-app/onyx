"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { CaretText } from "@/lib/contentEditable";
import type {
  ComposedMessage,
  LibraryMention,
  Mention,
} from "@/lib/chat/types";
import { MAX_MENTIONS_PER_MESSAGE } from "@/lib/chat/types";
import {
  libraryItemMention,
  libraryMentionTarget,
  LIBRARY_TRIGGER,
  mentionKey,
} from "@/lib/chat/mentions";
import {
  filterLibraryPickerEntries,
  useLibraryPickerEntries,
  useOpenLibraryItem,
} from "@/lib/library/hooks";
import { useEntryPicker } from "@/lib/skills/hooks";
import type { PickerEntry } from "@/lib/skills/picker";

/** `current` with each of `added` that it does not hold yet, while the
 * distinct mentions, with the text's `tiles`, stay within the limit: a
 * request sends no more. */
function addLibraryMentions(
  current: LibraryMention[],
  added: readonly LibraryMention[],
  tiles: readonly Mention[]
): LibraryMention[] {
  const held = new Set([...tiles, ...current].map(mentionKey));
  const next = [...current];
  for (const mention of added) {
    const key = mentionKey(mention);
    if (held.has(key) || held.size >= MAX_MENTIONS_PER_MESSAGE) continue;
    held.add(key);
    next.push(mention);
  }
  return next.length > current.length ? next : current;
}

interface LibraryAttachmentsOptions {
  /** The composer's text; with none, the `@` menu closes. */
  message: string;
  /** The mention tiles in the composer's text. */
  mentions: Mention[];
  /** Takes the picked `@word` out of the text; false when it is gone. */
  deleteToken: (token: CaretText) => boolean;
}

/**
 * The composer's attached Library files and folders: the `@` menu that
 * attaches them, as Ask Onyx does. They show as cards beside the files and
 * are sent as mentions.
 */
export function useLibraryAttachments({
  message,
  mentions,
  deleteToken,
}: LibraryAttachmentsOptions) {
  const [attached, setAttached] = useState<LibraryMention[]>([]);
  // Read after awaits, as the composer's `composedRef` is.
  const attachedRef = useRef(attached);
  useEffect(() => {
    attachedRef.current = attached;
  }, [attached]);
  const tilesRef = useRef(mentions);
  useEffect(() => {
    tilesRef.current = mentions;
  }, [mentions]);
  // Each distinct mention counts toward the limit, attached ones too.
  const pickedMentions = useMemo(
    () => new Set([...mentions, ...attached].map(mentionKey)),
    [mentions, attached]
  );

  // `query` is the word at the caret, which the picker reports also before
  // the menu opens.
  const [query, setQuery] = useState<string | null>(null);
  const fetchedEntries = useLibraryPickerEntries(query);
  // At the limit of distinct mentions, the `@` menu offers only what is
  // already attached, as the `/` menu does.
  const entries = useMemo(
    () =>
      pickedMentions.size < MAX_MENTIONS_PER_MESSAGE
        ? fetchedEntries
        : {
            ...fetchedEntries,
            library: fetchedEntries.library?.filter((entry) =>
              pickedMentions.has(mentionKey(libraryItemMention(entry.item)))
            ),
          },
    [fetchedEntries, pickedMentions]
  );
  const attachItem = useCallback(
    (entry: PickerEntry, token: CaretText) => {
      if (entry.kind !== "library" || !deleteToken(token)) return;
      setAttached((current) =>
        addLibraryMentions(
          current,
          [libraryItemMention(entry.item)],
          tilesRef.current
        )
      );
    },
    [deleteToken]
  );
  const picker = useEntryPicker({
    trigger: LIBRARY_TRIGGER,
    entries,
    filter: filterLibraryPickerEntries,
    onSelect: attachItem,
    spaces: true,
    onQueryChange: setQuery,
  });
  useEffect(() => {
    if (!message) picker.reset();
  }, [message, picker.reset]);

  /** Attaches each of `added` not attached yet. A link that replaces the
   * composer's text gives the keys of the items that go with that text. */
  const attach = useCallback(
    (added: readonly LibraryMention[], replaced?: ReadonlySet<string>) => {
      const tiles = replaced ? [] : tilesRef.current;
      setAttached((current) => {
        const kept = current.filter(
          (mention) => !replaced?.has(mentionKey(mention))
        );
        return addLibraryMentions(
          kept.length < current.length ? kept : current,
          added,
          tiles
        );
      });
    },
    []
  );
  const detach = useCallback(
    (mention: LibraryMention) =>
      setAttached((current) =>
        current.filter((kept) => mentionKey(kept) !== mentionKey(mention))
      ),
    []
  );
  /** The composed message with the attached Library items. */
  const withAttached = useCallback(
    (composed: ComposedMessage): ComposedMessage => ({
      ...composed,
      mentions: [...composed.mentions, ...attachedRef.current],
    }),
    []
  );

  const openLibraryItem = useOpenLibraryItem();
  // A Library item opens beside the unsent message, or in a new tab, so the
  // message stays.
  const open = useCallback(
    (mention: LibraryMention) =>
      openLibraryItem(libraryMentionTarget(mention), { newTab: true }),
    [openLibraryItem]
  );

  return {
    attached,
    setAttached,
    attach,
    detach,
    withAttached,
    open,
    pickedMentions,
    picker,
  };
}
