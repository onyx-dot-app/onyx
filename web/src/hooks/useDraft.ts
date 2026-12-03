"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useEventListener, useIsClient } from "@opal/hooks";

const STORAGE_PREFIX = "onyx:draft";
let chatDraftGeneration = 0;

export function getChatDraftGeneration(): number {
  return chatDraftGeneration;
}

export function invalidateChatDraftWrites(): void {
  chatDraftGeneration++;
}

export function draftKey(scope: string, entityId: string): string {
  return `${STORAGE_PREFIX}:${scope}:${entityId}`;
}

// "local" keeps the draft across reloads and closed tabs.
export type DraftStorage = "session" | "local";

function getStorage(kind: DraftStorage): Storage | null {
  if (typeof window === "undefined") return null;
  try {
    // Storage access throws when storage is blocked.
    return kind === "local" ? window.localStorage : window.sessionStorage;
  } catch {
    return null;
  }
}

export function clearDraft(key: string, kind: DraftStorage = "session") {
  const storage = getStorage(kind);
  if (!storage) return;
  try {
    storage.removeItem(key);
  } catch {
    // ignore
  }
}

function defaultIsEmpty<T>(value: T): boolean {
  if (value == null) return true;
  if (typeof value === "string") return value.trim().length === 0;
  return false;
}

/** Reads a draft now, also for a page that is not open. */
export function readDraft<T>(
  key: string,
  kind: DraftStorage = "session"
): T | null {
  const storage = getStorage(kind);
  if (!storage) return null;
  try {
    const raw = storage.getItem(key);
    return raw === null ? null : (JSON.parse(raw) as T);
  } catch {
    return null;
  }
}

/** Writes a draft now, also for a page that is not open. Empty values remove the key. */
export function writeDraft<T>(
  key: string,
  value: T,
  isEmpty: (value: T) => boolean = defaultIsEmpty,
  kind: DraftStorage = "session"
) {
  const storage = getStorage(kind);
  if (!storage) return;
  try {
    if (isEmpty(value)) {
      storage.removeItem(key);
    } else {
      storage.setItem(key, JSON.stringify(value));
    }
  } catch {
    // ignore
  }
}

export interface UseDraftOptions<T> {
  key: string | null;
  debounceMs?: number;
  isEmpty?: (value: T) => boolean;
  storage?: DraftStorage;
}

export interface UseDraftReturn<T> {
  draft: T | null;
  // Distinguishes "not read yet" from "read, nothing there".
  loaded: boolean;
  hasDraft: boolean;
  // Debounced unless debounceMs is zero; empty values remove the key.
  save: (value: T) => void;
  // Removes immediately and cancels any pending write.
  clear: () => void;
}

export function useDraft<T>({
  key,
  debounceMs = 300,
  isEmpty = defaultIsEmpty,
  storage = "session",
}: UseDraftOptions<T>): UseDraftReturn<T> {
  // Consumers re-seed when the key or storage backend changes.
  const [entry, setEntry] = useState<{
    key: string;
    storage: DraftStorage;
    draft: T | null;
  } | null>(null);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const writeRef = useRef<(() => void) | null>(null);
  const isEmptyRef = useRef(isEmpty);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- keeps the latest isEmpty in a ref for the debounced write timer that save starts; save keeps a stable identity
  useEffect(() => {
    isEmptyRef.current = isEmpty;
  }, [isEmpty]);

  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- reads the stored draft from sessionStorage or localStorage after commit; callers gate saves on the committed loaded false-to-true edge per key
  useEffect(() => {
    setEntry(
      key === null ? null : { key, storage, draft: readDraft<T>(key, storage) }
    );
  }, [key, storage]);

  const isClient = useIsClient();

  // Cancel a pending write on key change/unmount so it can't land under the old
  // key.
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- clears the pending draft write timer on key change or unmount
  useEffect(() => {
    return () => {
      if (timerRef.current !== null) {
        clearTimeout(timerRef.current);
        timerRef.current = null;
      }
    };
  }, [key, storage]);

  // A page unload skips React cleanup, so write the pending value before the
  // timer is lost.
  useEventListener(isClient ? window : null, "pagehide", () => {
    if (timerRef.current === null) return;
    clearTimeout(timerRef.current);
    writeRef.current?.();
  });

  const save = useCallback(
    (value: T) => {
      if (key === null) return;
      if (timerRef.current !== null) clearTimeout(timerRef.current);
      const write = () => {
        timerRef.current = null;
        writeDraft(key, value, isEmptyRef.current, storage);
      };
      if (debounceMs === 0) write();
      else {
        writeRef.current = write;
        timerRef.current = setTimeout(write, debounceMs);
      }
    },
    [key, debounceMs, storage]
  );

  const clear = useCallback(() => {
    if (key === null) return;
    if (timerRef.current !== null) {
      clearTimeout(timerRef.current);
      timerRef.current = null;
    }
    clearDraft(key, storage);
    setEntry({ key, storage, draft: null });
  }, [key, storage]);

  const loaded =
    entry !== null && entry.key === key && entry.storage === storage;
  const draft = loaded ? entry.draft : null;
  const hasDraft = draft !== null && !isEmpty(draft);

  return { draft, loaded, hasDraft, save, clear };
}
