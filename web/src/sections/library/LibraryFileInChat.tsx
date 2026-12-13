"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { Button, Modal } from "@opal/components";
import { toast } from "@opal/layouts";
import { SvgArrowRight, SvgHistory, SvgInfoSmall } from "@opal/icons";
import { useNavigation, useSearchParams } from "@opal/navigation";
import type { PublishedFile } from "@/app/app/services/streamingModels";
import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import { INITIAL_RIGHT_PANEL, rightPanelFileTab } from "@/lib/chat/rightPanel";
import { isNotFoundError } from "@/lib/fetcher";
import { useLibraryFile } from "@/lib/library/hooks";
import { LIBRARY_PATH, libraryFileHref } from "@/lib/library/paths";
import type { LibraryFileDetail } from "@/lib/library/types";
import { useLibraryItemActions } from "@/sections/library/LibraryItemActions";
import {
  FileDetails,
  FileVersions,
} from "@/sections/library/LibraryFileDetails";
import MoreMenu from "@/sections/customize/MoreMenu";
import { Logo } from "@/lib/app/components";
import { useAppPosition } from "@/lib/navigation/hooks";
import { FILE_MENTION_TRIGGER } from "@/lib/chat/mentions";
import type { ComposedMessage } from "@/lib/chat/types";

/** The Library file and version that the new chat's URL names. */
function useLibraryFileParams(): { fileId: string | null; version: number } {
  const searchParams = useSearchParams();
  return {
    fileId: searchParams?.get(SEARCH_PARAM_NAMES.LIBRARY_FILE) ?? null,
    version: Number(searchParams?.get(SEARCH_PARAM_NAMES.LIBRARY_VERSION)),
  };
}

/** A version of a Library file, as the chat panel opens a file. */
function libraryPublishedFile(
  detail: LibraryFileDetail,
  version: number
): PublishedFile | null {
  const { file, breadcrumb } = detail;
  const shown =
    detail.versions.find((each) => each.version === version) ??
    detail.versions[0];
  if (!shown) return null;
  const path = `/${[...breadcrumb.slice(1).map((crumb) => crumb.name), file.name].join("/")}`;
  return {
    file_id: shown.file_id,
    name: file.name,
    title: shown.title,
    path,
    display_path: path.slice(1),
    size: shown.size ?? 0,
    mime_type: shown.mime_type ?? "application/octet-stream",
    artifact_id: file.id,
    version: shown.version,
    chat_id: file.chat_id,
    thumbnail_file_id: shown.thumbnail_file_id,
  };
}

/**
 * Opens the Library file that the URL names in the new chat's panel, at full
 * size, as Claude opens an artifact: the panel covers the empty chat until the
 * user asks Onyx about the file. A new chat without one has no panel.
 */
export function useLibraryFileDraft(sessionId: string | null): void {
  const t = useTranslations("library");
  const navigation = useNavigation();
  const { fileId, version } = useLibraryFileParams();
  const { data: detail, error } = useLibraryFile(
    sessionId === null ? fileId : null
  );
  // The file and version that the panel opened, so a reload of the file's
  // details keeps the user's size and tabs
  const openedRef = useRef<string | null>(null);

  useEffect(() => {
    if (sessionId !== null) return;
    const store = useChatSessionStore.getState();
    if (!fileId) {
      openedRef.current = null;
      if (store.draftRightPanel !== INITIAL_RIGHT_PANEL)
        store.setDraftRightPanel(INITIAL_RIGHT_PANEL);
      return;
    }
    if (!detail || detail.file.id !== fileId) return;
    const file = libraryPublishedFile(detail, version);
    if (!file) return;
    const key = `${fileId}:${file.version}`;
    const tab = rightPanelFileTab(file);
    const pinned = file.version !== detail.file.version;
    const draft = store.draftRightPanel;
    if (openedRef.current === key && draft.tabs.length > 0) {
      // A rename or move reaches the open tab
      store.setDraftRightPanel({
        ...draft,
        tabs: draft.tabs.map((each) =>
          typeof each === "object" &&
          "file" in each &&
          each.file.artifact_id === fileId
            ? { file, pinned }
            : each
        ),
      });
      return;
    }
    openedRef.current = key;
    store.setDraftRightPanel({
      ...INITIAL_RIGHT_PANEL,
      proportion: draft.proportion,
      // Another version of the open file keeps the chat beside it
      mode:
        draft.mode === "medium" && draft.activeId === tab ? "medium" : "full",
      tabs: [{ file, pinned }],
      activeId: tab,
      history: [tab],
      seenFileIds: [file.file_id],
      seenInitialized: true,
    });
  }, [sessionId, fileId, version, detail]);

  useEffect(() => {
    if (!fileId || !error || sessionId !== null) return;
    toast.error(
      isNotFoundError(error)
        ? t("file.unavailable")
        : t("toasts.error", { detail: error.message })
    );
    navigation.go(LIBRARY_PATH, { replace: true });
  }, [fileId, error, sessionId, navigation, t]);
}

/**
 * The newest version of the new chat's Library file, as the chat's file list:
 * a tab of an older version says which version it shows.
 */
export function useLibraryDraftFiles(
  sessionId: string | null
): PublishedFile[] | null {
  const { fileId } = useLibraryFileParams();
  const { data: detail } = useLibraryFile(sessionId === null ? fileId : null);
  return useMemo(() => {
    if (sessionId !== null || !detail || detail.file.id !== fileId) return null;
    const newest = libraryPublishedFile(detail, detail.file.version);
    return newest ? [newest] : null;
  }, [sessionId, detail, fileId]);
}

interface LibraryFileActionsProps {
  fileId: string;
  // The version that the panel shows
  version: number | null;
  // Starts a chat with the file: the chat comes beside the panel with the
  // file mentioned in the composer
  onEditInChat: (composed: ComposedMessage) => void;
}

/**
 * A Library file's actions in the chat panel's URL bar: Edit in chat, and a menu
 * with its details, version history, rename, move and delete.
 */
export function LibraryFileActions({
  fileId,
  version,
  onEditInChat,
}: LibraryFileActionsProps) {
  const t = useTranslations("library");
  const navigation = useNavigation();
  const appPosition = useAppPosition();
  const { data: detail } = useLibraryFile(fileId);
  const actions = useLibraryItemActions({
    onDeleted: () => navigation.go(LIBRARY_PATH),
  });
  const [dialog, setDialog] = useState<"details" | "history" | null>(null);
  if (!detail) return null;
  const { file } = detail;
  const shown = version ?? file.version;
  const close = () => setDialog(null);

  return (
    <>
      {actions.dialogs}
      {dialog && (
        <Modal open onOpenChange={(open) => !open && close()}>
          <Modal.Content width="sm">
            <Modal.Header
              icon={dialog === "details" ? SvgInfoSmall : SvgHistory}
              title={
                dialog === "details"
                  ? t("file.details.title")
                  : t("file.versions.title")
              }
              onClose={close}
            />
            <Modal.Body padding={1} alignItems="stretch">
              {dialog === "details" ? (
                <FileDetails detail={detail} />
              ) : (
                <FileVersions detail={detail} shown={shown} onOpened={close} />
              )}
            </Modal.Body>
          </Modal.Content>
        </Modal>
      )}
      {/* The user's chat with the file, or a new one that mentions it */}
      <Button
        size="sm"
        prominence="secondary"
        rightIcon={Logo}
        aria-label={t("file.editInChat")}
        tooltip={t("file.editInChat")}
        {...(detail.latest_chat_id
          ? appPosition.linkToChat(detail.latest_chat_id)
          : {
              onClick: () =>
                onEditInChat({
                  message: `${FILE_MENTION_TRIGGER}${file.name} `,
                  mentions: [
                    {
                      type: "file",
                      library_file_id: file.id,
                      name: file.name,
                      index: 0,
                    },
                  ],
                }),
            })}
      >
        {t("file.editWith")}
      </Button>
      <MoreMenu
        label={t("card.menu")}
        items={[
          ...(shown !== file.version
            ? [
                {
                  kind: "action" as const,
                  id: "latest",
                  title: t("file.versions.backToLatest"),
                  icon: SvgArrowRight,
                  onSelect: () =>
                    navigation.go(libraryFileHref(file.id), { replace: true }),
                },
              ]
            : []),
          {
            kind: "action" as const,
            id: "details",
            title: t("file.details.title"),
            icon: SvgInfoSmall,
            onSelect: () => setDialog("details"),
          },
          ...(detail.versions.length > 1
            ? [
                {
                  kind: "action" as const,
                  id: "history",
                  title: t("file.versions.title"),
                  icon: SvgHistory,
                  onSelect: () => setDialog("history"),
                },
              ]
            : []),
          ...actions
            .fileMenu(file)
            .filter(
              (item) =>
                item.kind === "action" &&
                ["rename", "move", "delete"].includes(item.id)
            ),
        ]}
      />
    </>
  );
}
