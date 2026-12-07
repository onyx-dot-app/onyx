import {
  createContext,
  useCallback,
  useMemo,
  useState,
  type ReactNode,
} from "react";

export interface DraftState {
  text: string;
  clientIds: string[];
}

export interface ComposerDraftValue {
  drafts: Record<string, DraftState>;
  setText: (draftKey: string, text: string) => void;
  addFiles: (draftKey: string, clientIds: string[]) => void;
  removeFile: (draftKey: string, id: string) => void;
  consume: (draftKey: string, submitted: DraftState | undefined) => void;
  consumeAttachments: (
    draftKey: string,
    submitted: DraftState | undefined,
  ) => void;
}

export const ComposerDraftContext = createContext<
  ComposerDraftValue | undefined
>(undefined);

const EMPTY_DRAFT: DraftState = { text: "", clientIds: [] };

export function ComposerDraftProvider({ children }: { children: ReactNode }) {
  const [drafts, setDrafts] = useState<Record<string, DraftState>>({});

  const setText = useCallback((draftKey: string, text: string) => {
    setDrafts((prev) => {
      const current = prev[draftKey] ?? EMPTY_DRAFT;
      return { ...prev, [draftKey]: { ...current, text } };
    });
  }, []);

  const addFiles = useCallback((draftKey: string, clientIds: string[]) => {
    if (clientIds.length === 0) return;
    setDrafts((prev) => {
      const current = prev[draftKey] ?? EMPTY_DRAFT;
      const fresh = clientIds.filter((id) => !current.clientIds.includes(id));
      if (fresh.length === 0) return prev;
      return {
        ...prev,
        [draftKey]: { ...current, clientIds: [...current.clientIds, ...fresh] },
      };
    });
  }, []);

  const removeFile = useCallback((draftKey: string, id: string) => {
    setDrafts((prev) => {
      const current = prev[draftKey];
      if (!current || !current.clientIds.includes(id)) return prev;
      return {
        ...prev,
        [draftKey]: {
          ...current,
          clientIds: current.clientIds.filter((clientId) => clientId !== id),
        },
      };
    });
  }, []);

  const consume = useCallback(
    (draftKey: string, submitted: DraftState | undefined) => {
      setDrafts((prev) => {
        if (!submitted || prev[draftKey] !== submitted) return prev;
        const next = { ...prev };
        delete next[draftKey];
        return next;
      });
    },
    [],
  );

  const consumeAttachments = useCallback(
    (draftKey: string, submitted: DraftState | undefined) => {
      setDrafts((prev) => {
        const current = prev[draftKey];
        if (!current || current !== submitted || current.clientIds.length === 0)
          return prev;
        return { ...prev, [draftKey]: { ...current, clientIds: [] } };
      });
    },
    [],
  );

  const value = useMemo<ComposerDraftValue>(
    () => ({
      drafts,
      setText,
      addFiles,
      removeFile,
      consume,
      consumeAttachments,
    }),
    [drafts, setText, addFiles, removeFile, consume, consumeAttachments],
  );

  return (
    <ComposerDraftContext.Provider value={value}>
      {children}
    </ComposerDraftContext.Provider>
  );
}
