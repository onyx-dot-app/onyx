"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { useFormatter, useTranslations } from "next-intl";
import useSWR from "swr";
import type {
  LibraryFileDetail,
  LibraryFileVersionSnapshot,
} from "@onyx-ai/shared/api";
import { Button, Card, InputSwitch, Modal, Text } from "@opal/components";
import {
  Content,
  IllustrationContent,
  KeyValue,
  Section,
  toast,
} from "@opal/layouts";
import { LineLoader } from "@opal/loaders";
import {
  SvgArrowRight,
  SvgColumn,
  SvgExternalLink,
  SvgHistory,
  SvgInfoSmall,
  SvgRevert,
} from "@opal/icons";
import type { IconFunctionComponent } from "@opal/types";
import SvgEmpty from "@opal/illustrations/empty";
import SvgNoResult from "@opal/illustrations/no-result";
import { useNavigation, useSearchParams } from "@opal/navigation";
import type { PublishedFile } from "@/app/app/services/streamingModels";
import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import { useFormatBytes } from "@/hooks/useFormatBytes";
import { Logo } from "@/lib/app/components";
import { FILE_MENTION_TRIGGER } from "@/lib/chat/mentions";
import { INITIAL_RIGHT_PANEL, rightPanelFileTab } from "@/lib/chat/rightPanel";
import type { ComposedMessage } from "@/lib/chat/types";
import { isNotFoundError } from "@/lib/fetcher";
import { resolveFilePreviewFormat } from "@/lib/filePreview/format";
import { loadChatFilePreview } from "@/lib/filePreview/loadChatFilePreview";
import { useLibraryFile, useLibraryRun } from "@/lib/library/hooks";
import { restoreVersion, updateItem } from "@/lib/library/svc";
import { LIBRARY_PATH, libraryFileHref } from "@/lib/library/utils";
import { useAppPosition } from "@/lib/navigation/hooks";
import { routeWithQuery } from "@/lib/routes";
import { DiffBody } from "@/lib/timeline/components/bodies/DiffBody";
import MoreMenu from "@/sections/customize/MoreMenu";
import { useLibraryTimeAgo } from "@/sections/library/LibraryCards";
import { useLibraryItemActions } from "@/sections/library/LibraryItemActions";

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
  const actions = useLibraryItemActions(() => navigation.go(LIBRARY_PATH));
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
              title={t(
                dialog === "details"
                  ? "file.details.title"
                  : "file.versions.title"
              )}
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
            .menu({ kind: "file", item: file })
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

interface FileDetailsProps {
  detail: LibraryFileDetail;
}

function FileDetails({ detail }: FileDetailsProps) {
  const { file } = detail;
  const t = useTranslations("library");
  const ago = useLibraryTimeAgo();
  const format = useFormatter();
  const formatBytes = useFormatBytes();
  const navigation = useNavigation();
  const run = useLibraryRun();
  const [searchable, setSearchable] = useState(file.searchable);
  // The first version: when the file was made
  const created = detail.versions.at(-1);
  const location = detail.breadcrumb
    .map((crumb, index) => (index === 0 ? t("breadcrumb.root") : crumb.name))
    .join(" / ");
  const row = {
    flexDirection: "row",
    justifyContent: "between",
    alignItems: "center",
    height: "auto",
  } as const;

  return (
    <Section gap={3} alignItems="stretch" height="auto" padding={1}>
      <KeyValue label={t("file.details.location")} value={location} />
      <KeyValue
        label={t("file.details.modified")}
        value={ago(file.updated_at)}
      />
      {created && (
        <KeyValue
          label={t("file.details.created")}
          value={format.dateTime(new Date(created.created_at), {
            dateStyle: "medium",
            timeStyle: "short",
          })}
        />
      )}
      {file.size !== null && (
        <KeyValue
          label={t("file.details.size")}
          value={formatBytes(file.size)}
        />
      )}
      <Section {...row} gap={2}>
        <Text font="main-ui-body" color="text-03">
          {t("file.details.origin")}
        </Text>
        {!file.uploaded && file.chat_id ? (
          <Button
            size="sm"
            prominence="tertiary"
            rightIcon={SvgExternalLink}
            {...navigation.linkTo(
              routeWithQuery("/app", {
                [SEARCH_PARAM_NAMES.CHAT_ID]: file.chat_id,
              })
            )}
          >
            {t("file.details.openChat")}
          </Button>
        ) : (
          <Text font="main-ui-body" color="text-04">
            {t(
              file.uploaded
                ? "file.details.uploaded"
                : "file.details.unknownChat"
            )}
          </Text>
        )}
      </Section>
      <Card padding={3} border="solid" color="transparent">
        <Section {...row} gap={3}>
          <Content
            title={t("file.details.searchable")}
            description={t("file.details.searchableDescription")}
          />
          <InputSwitch
            aria-label={t("file.details.searchable")}
            checked={searchable}
            onCheckedChange={async (on) => {
              setSearchable(on);
              const saved = await run(
                () =>
                  updateItem({ kind: "file", id: file.id }, { searchable: on }),
                t("toasts.searchable", { on: String(on), name: file.name })
              );
              if (!saved) setSearchable(!on);
            }}
          />
        </Section>
      </Card>
    </Section>
  );
}

interface FileVersionsProps {
  detail: LibraryFileDetail;
  // The version the viewer shows
  shown: number;
  // After a version opens or is restored, so the dialog can close
  onOpened: () => void;
}

function FileVersions({ detail, shown, onOpened }: FileVersionsProps) {
  const { file, versions } = detail;
  const t = useTranslations("library.file.versions");
  const ago = useLibraryTimeAgo();
  const navigation = useNavigation();
  const run = useLibraryRun();
  const [comparing, setComparing] = useState<LibraryFileVersionSnapshot | null>(
    null
  );
  const format = resolveFilePreviewFormat(
    file.name,
    file.mime_type ?? "application/octet-stream"
  ).kind;
  const comparable =
    format === "code" || format === "markdown" || format === "csv";
  const latest = versions[0];

  return (
    <Section gap={1} alignItems="stretch" height="auto" padding={1}>
      {comparing && latest && (
        <CompareModal
          name={file.name}
          from={comparing}
          to={latest}
          onClose={() => setComparing(null)}
        />
      )}
      {versions.map((version) => {
        const { version: number } = version;
        const isLatest = number === file.version;
        const isShown = number === shown;
        const button = (
          key: "open" | "restore" | "compare",
          icon: IconFunctionComponent,
          onClick: () => void
        ) => (
          <Button
            size="sm"
            prominence="tertiary"
            icon={icon}
            aria-label={t(key, { number })}
            tooltip={t(key, { number })}
            onClick={onClick}
          />
        );
        return (
          <Card
            key={number}
            padding={2}
            border={isShown ? "solid" : "none"}
            color="transparent"
          >
            <Section
              flexDirection="row"
              justifyContent="between"
              alignItems="start"
              height="auto"
              gap={2}
            >
              <Content
                title={t("number", { number })}
                description={[version.version_reason, ago(version.created_at)]
                  .filter(Boolean)
                  .join(" · ")}
                descriptionMaxLines={2}
                badge={
                  isLatest
                    ? { title: t("latest") }
                    : isShown
                      ? { title: t("viewing"), color: "info" }
                      : undefined
                }
              />
              <Section
                flexDirection="row"
                width="auto"
                justifyContent="end"
                alignItems="center"
                height="auto"
                gap={0.5}
              >
                {!isShown &&
                  button("open", SvgExternalLink, () => {
                    navigation.go(libraryFileHref(file.id, number), {
                      replace: true,
                      scroll: false,
                    });
                    onOpened();
                  })}
                {!isLatest &&
                  button("restore", SvgRevert, () =>
                    run(
                      async () => {
                        await restoreVersion(file.id, number, file.version);
                        navigation.go(libraryFileHref(file.id), {
                          replace: true,
                        });
                        onOpened();
                      },
                      t("restored", { number })
                    )
                  )}
                {!isLatest &&
                  comparable &&
                  button("compare", SvgColumn, () => setComparing(version))}
              </Section>
            </Section>
          </Card>
        );
      })}
      {!comparable && versions.length > 1 && (
        <Text as="p" font="secondary-body" color="text-03">
          {t("compareUnavailable")}
        </Text>
      )}
    </Section>
  );
}

/** A version's text, for Compare; null when it is not text. */
async function loadVersionText(
  fileId: string,
  name: string
): Promise<string | null> {
  const preview = await loadChatFilePreview(fileId, name);
  if (preview.kind === "code" || preview.kind === "markdown")
    return preview.text;
  return preview.kind === "csv" ? preview.sheets[0].csv : null;
}

interface CompareModalProps {
  name: string;
  from: LibraryFileVersionSnapshot;
  to: LibraryFileVersionSnapshot;
  onClose: () => void;
}

/** The changes from an older version to the latest, as a diff. */
function CompareModal({ name, from, to, onClose }: CompareModalProps) {
  const t = useTranslations("library.file.versions");
  const { data, error } = useSWR(
    ["library-compare", from.file_id, to.file_id],
    async () => {
      const [oldText, newText] = await Promise.all([
        loadVersionText(from.file_id, name),
        loadVersionText(to.file_id, name),
      ]);
      if (oldText === null || newText === null)
        throw new Error(t("compareFailed"));
      return { oldText, newText };
    },
    { revalidateOnFocus: false }
  );
  return (
    <Modal open onOpenChange={(open) => !open && onClose()}>
      <Modal.Content width="xl" height="lg">
        <Modal.Header
          icon={SvgColumn}
          title={t("compareTitle", { from: from.version, to: to.version })}
          onClose={onClose}
        />
        <Modal.Body padding={2} alignItems="stretch">
          {error ? (
            <IllustrationContent
              illustration={SvgNoResult}
              title={t("compareFailed")}
            />
          ) : !data ? (
            <LineLoader lines={6} />
          ) : data.oldText === data.newText ? (
            <IllustrationContent
              illustration={SvgEmpty}
              title={t("noChanges")}
            />
          ) : (
            <DiffBody
              title={name}
              oldText={data.oldText}
              newText={data.newText}
            />
          )}
        </Modal.Body>
      </Modal.Content>
    </Modal>
  );
}
