"use client";

import { createContext, useCallback, useContext } from "react";
import { useTranslations } from "next-intl";
import { toast } from "@opal/layouts";
import type { PublishedFile } from "@/app/app/services/streamingModels";
import { fetchChatArtifact } from "@/lib/chat/svc";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";

export interface PublishedFilesPanel {
  chatId: string | null;
  openFile: (file: PublishedFile, pinVersion?: boolean) => void;
  showFiles: () => void;
  /**
   * Shows a document that the model writes, while its text streams
   * (lib/chat/documentDrafts.ts): a new file's `name`, or the Library file
   * `fileId` that gets a new version. Without `focus`, it only adds the
   * draft's tab. False when the panel cannot name it. Only a panel that
   * follows a live chat has it.
   */
  showDraft?: (draft: {
    id: string;
    name: string | null;
    fileId: string | null;
    focus: boolean;
  }) => boolean;
  /** Adds a file's tab and shows nothing new. Only a live chat's panel. */
  addFile?: (file: PublishedFile) => void;
  /**
   * The draft's write ended: its tab shows the saved Library file, or closes
   * when `file` is null (no new version, a failure or a Stop).
   */
  settleDraft?: (draftId: string, file: PublishedFile | null) => void;
}

/**
 * The chat's Files panel. The chat page and the shared view provide it; a
 * page without the panel (NRF) does not, and its cards preview in a modal.
 */
export const PublishedFilesPanelContext =
  createContext<PublishedFilesPanel | null>(null);

let latestPanelOpen = 0;

/**
 * Opens a chat file, such as a Library file, in this chat's panel, pinned
 * to `version` when one is given. Only the latest call opens its file, and
 * only while the user stays in the same chat. False, and nothing done, on a
 * page with no panel.
 */
export function useOpenFileInPanel(): (
  artifactId: string,
  version?: number | null,
  beforeOpen?: () => void
) => boolean {
  const panel = useContext(PublishedFilesPanelContext);
  const t = useTranslations("chat.messages");
  return useCallback(
    (artifactId, version = null, beforeOpen) => {
      if (!panel) return false;
      const call = ++latestPanelOpen;
      const sessionId = useChatSessionStore.getState().currentSessionId;
      const stillLatest = () =>
        call === latestPanelOpen &&
        useChatSessionStore.getState().currentSessionId === sessionId;
      fetchChatArtifact(artifactId, version).then(
        (file) => {
          if (!stillLatest()) return;
          beforeOpen?.();
          panel.openFile(file, version !== null);
        },
        () => {
          if (stillLatest())
            toast.error(t("memoizedLink.artifactError.message"));
        }
      );
      return true;
    },
    [panel, t]
  );
}
