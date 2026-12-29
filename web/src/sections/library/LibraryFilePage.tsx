"use client";

import { askOnyxLink as askOnyxLinkOf } from "@/lib/library/askOnyx";
import { useCallback, useEffect, useRef } from "react";
import { useFormatter, useTranslations } from "next-intl";
import { Button, type DropdownMenuItem } from "@opal/components";
import { ErrorState, Section } from "@opal/layouts";
import { PageLoader } from "@opal/loaders";
import { SvgInfo } from "@opal/icons";
import { NavLink, useNavigation, useSearchParams } from "@opal/navigation";
import { richNodes } from "@opal/utils";
import useScreenSize from "@/hooks/useScreenSize";
import { usePageDocumentTitle } from "@/lib/app/hooks";
import { MissingState } from "@/lib/common/components";
import { resolveFilePreviewFormat } from "@/lib/filePreview/format";
import { isLibraryItemGone, newestKnownVersion } from "@/lib/library/constants";
import {
  useLibraryDrives,
  useLibraryFile,
  useLibraryVersions,
  useLibraryFileDrawer,
  useLibraryViewer,
  useRecordLibraryView,
  useRestoreLibraryVersion,
} from "@/lib/library/hooks";
import {
  useLibraryCrumbs,
  useLibraryPersonName,
  useLibraryVersionMaker,
} from "@/lib/library/labelHooks";
import { liveViewOf } from "@/lib/library/live/feed";
import { highlightOf, type LiveChange } from "@/lib/library/live/highlight";
import { useLibraryLiveFile } from "@/lib/library/live/hooks";
import {
  isLibraryId,
  LIBRARY_MY_FILES_PATH,
  LIBRARY_PATH,
  libraryFileHref,
  libraryFolderHref,
  parseLibraryVersion,
} from "@/lib/library/paths";
import type {
  LibraryChild,
  LibraryFileView,
  LibraryOwner,
  LibraryVersionView,
} from "@/lib/library/types";
import { useAppPosition } from "@/lib/navigation/hooks";
import { ArtifactUnavailable } from "@/sections/chat/ArtifactLinkPage";
import type { DocumentMeta } from "@/sections/library/LibraryFileCanvas";
import LibraryFileContent from "@/sections/library/LibraryFileContent";
import LibraryFileDrawer from "@/sections/library/LibraryFileDrawer";
import LibraryFileHeader from "@/sections/library/LibraryFileHeader";
import LibraryLiveNotice from "@/sections/library/LibraryLiveNotice";
import LibraryOlderVersionBar from "@/sections/library/LibraryOlderVersionBar";
import type { ShownVersion } from "@/sections/library/types";
import { useLibraryItemActions } from "@/sections/library/useLibraryItemActions";

interface VersionNotFoundProps {
  fileId: string;
}

/** A `?version=N` that the file does not have, or that the viewer cannot read. */
function VersionNotFound({ fileId }: VersionNotFoundProps) {
  const t = useTranslations("library.file.versionNotFound");
  return (
    <MissingState
      title={t("title")}
      description={t("description")}
      action={{ label: t("openNewest"), href: libraryFileHref(fileId) }}
      gap={4}
    />
  );
}

interface VersionsQuery {
  data: LibraryVersionView[] | undefined;
  error: Error | undefined;
}

/**
 * The version to show. `undefined`: it still loads; `null`: no such version
 * for this viewer.
 */
function shownVersionOf(
  file: LibraryFileView,
  requested: number | null,
  badVersion: boolean,
  versions: VersionsQuery
): ShownVersion | null | undefined {
  if (badVersion) return null;
  if (requested === null || requested === file.newest_version)
    return {
      version: file.newest_version,
      fileId: file.file_id,
      size: file.size,
      modifiedAt: file.updated_at,
    };
  if (!versions.data)
    return isLibraryItemGone(versions.error) ? null : undefined;
  const match = versions.data.find((v) => v.version === requested);
  return match
    ? {
        version: match.version,
        fileId: match.file_id,
        size: match.size,
        modifiedAt: match.created_at,
      }
    : null;
}

/** The file as a list row, for the row actions. Download takes `shown`. */
function fileRow(
  file: LibraryFileView,
  shown: ShownVersion | null | undefined,
  newestByOnyx: boolean
): LibraryChild {
  return {
    kind: "file",
    id: file.id,
    name: file.name,
    updated_at: file.updated_at,
    size: file.size,
    mime_type: file.mime_type,
    file_id: shown?.fileId ?? file.file_id,
    searchable: file.searchable,
    searchable_off_by_folder: file.searchable_off_by_folder,
    location: file.breadcrumb,
    thumbnail_file_id: null,
    newest_version: file.newest_version,
    newest_made_by_onyx: newestByOnyx,
    newest_author: null,
  };
}

/** "Drafted by Onyx for Dana · Nov 18", or "Edited by you · Nov 18". */
function useVersionMeta(
  shown: ShownVersion | null | undefined,
  entry: LibraryVersionView | undefined,
  viewer: LibraryOwner
): DocumentMeta {
  const t = useTranslations("library.file");
  const format = useFormatter();
  const appPosition = useAppPosition();
  const personName = useLibraryPersonName();
  const makerOf = useLibraryVersionMaker(viewer);
  if (!shown) return "";
  const modified = new Date(shown.modifiedAt);
  const date = format.dateTime(modified, {
    month: "short",
    day: "numeric",
    ...(modified.getFullYear() !== new Date().getFullYear() && {
      year: "numeric",
    }),
  });
  if (!entry) return date;
  const maker = makerOf(entry);
  if (maker.kind === "onyx") {
    const chatId = entry.chat_id ?? null;
    const forPerson = maker.person ?? personName(viewer);
    return richNodes(
      t.rich("meta.onyx", {
        owner: forPerson.label,
        who: forPerson.who,
        date,
        chat: (chunks) =>
          chatId ? (
            <NavLink
              data-testid="library-file-origin-chat"
              href={appPosition.linkToChat(chatId).href}
              className="underline hover:text-text-05"
            >
              {chunks}
            </NavLink>
          ) : (
            chunks
          ),
      })
    );
  }
  const by =
    maker.kind === "person"
      ? maker.person
      : { label: t("versions.unknownAuthor"), who: "other" as const };
  return t("meta.person", { author: by.label, who: by.who, date });
}

interface LibraryFilePageProps {
  fileId: string;
}

/**
 * A Library file, document first: a slim header with the breadcrumb and the
 * actions, the document on a gray canvas, and Details and Versions in a
 * drawer. `?version=N` shows an older version; `?tab=versions` opens the
 * drawer on Versions.
 */
export default function LibraryFilePage({ fileId }: LibraryFilePageProps) {
  const t = useTranslations("library.file");
  const navigation = useNavigation();
  const appPosition = useAppPosition();
  const { isMobile } = useScreenSize();
  const searchParams = useSearchParams();

  const badId = !isLibraryId(fileId);
  const fileQuery = useLibraryFile(badId ? null : fileId);
  const file = fileQuery.data;
  const viewer = useLibraryViewer();
  const drives = useLibraryDrives();
  const myRootId = drives.root?.id ?? null;
  const { locationOf } = useLibraryCrumbs(myRootId);
  usePageDocumentTitle(file?.name ?? null);
  const versions = useLibraryVersions(badId ? null : fileId);
  const drawer = useLibraryFileDrawer(fileId);

  const fileSource = useCallback(() => file?.folder_id, [file?.folder_id]);
  const itemActions = useLibraryItemActions({
    moveSourceOf: fileSource,
    myRootId,
    // A deleted file has no page: go to its folder, or to the Library home
    // when its folder is not known.
    onRemoved: () =>
      navigation.go(file ? libraryFolderHref(file.folder_id) : LIBRARY_PATH),
  });

  const rawVersion = searchParams?.get("version") ?? null;
  const requested = parseLibraryVersion(rawVersion);
  // "?version=abc" names no version, like a number the file does not have.
  const badVersion = rawVersion !== null && requested === null;
  const live = useLibraryLiveFile(badVersion ? undefined : file, requested);
  const chipRef = useRef<HTMLButtonElement>(null);
  useRecordLibraryView(file ? file.id : null);

  const shown = file
    ? shownVersionOf(file, requested, badVersion, versions)
    : undefined;
  const versionOf = (version: number | undefined) =>
    versions.data?.find((v) => v.version === version);
  const meta = useVersionMeta(shown, versionOf(shown?.version), viewer);
  const newestKnown = file ? newestKnownVersion(file, versions.data) : 0;
  const restore = useRestoreLibraryVersion(fileId, newestKnown, requested);

  if (badId || (fileQuery.error && isLibraryItemGone(fileQuery.error)))
    return (
      <ArtifactUnavailable
        action={{ label: t("openMyFiles"), href: LIBRARY_MY_FILES_PATH }}
      />
    );
  if (fileQuery.error)
    return (
      <Section height="full">
        <ErrorState
          title={t("loadError")}
          action={
            <Button
              prominence="secondary"
              onClick={() => void fileQuery.refresh()}
            >
              {t("retry")}
            </Button>
          }
        />
      </Section>
    );
  if (!file) return <PageLoader />;

  const wantsOlder = requested !== null && requested !== file.newest_version;
  const versionsFailed =
    wantsOlder &&
    versions.error !== undefined &&
    !isLibraryItemGone(versions.error);
  const olderVersion =
    shown && shown.version !== file.newest_version ? shown.version : null;
  const liveView = liveViewOf(live.event, file.id, shown?.version ?? null);
  const followLive = requested === null;
  const liveEntry = live.event?.entry;
  // After more than one version the marks would show only the last.
  const liveChange: LiveChange | undefined =
    followLive &&
    liveView === "changed" &&
    live.event?.arrived === 1 &&
    liveEntry
      ? { storedFileId: liveEntry.file_id, change: liveEntry.change }
      : undefined;
  const highlight = liveChange
    ? highlightOf(
        resolveFilePreviewFormat(file.name, file.mime_type),
        liveChange
      )
    : null;
  // The version that the page showed before the change, while it is there.
  const restoreBefore =
    liveView === "changed" ? versionOf(live.event?.seenFrom) : undefined;

  const trail = [...file.breadcrumb, { id: file.id, name: file.name }];
  const location = locationOf(file.breadcrumb);
  const askOnyxLink = askOnyxLinkOf(appPosition, file);
  const detailsItem: DropdownMenuItem = {
    kind: "action",
    id: "details",
    title: t("menu.details"),
    icon: SvgInfo,
    onSelect: () => drawer.open("details"),
  };
  const row = fileRow(
    file,
    shown,
    versionOf(file.newest_version)?.made_by_onyx ?? false
  );
  const menu = itemActions
    .rowActions(row)
    .flatMap((item): DropdownMenuItem[] => {
      if (item.kind !== "action") return [item];
      // The header has its own Ask Onyx, except on a phone.
      if (item.id === "ask-onyx") return isMobile ? [item] : [];
      // A version that is not there has nothing to download.
      if (item.id === "download" && !shown) return [];
      if (item.id === "version-history")
        return [
          { ...item, onSelect: () => drawer.open("versions") },
          detailsItem,
        ];
      return [item];
    });

  // The full-screen drawer covers the page.
  const covered = isMobile && drawer.tab !== null;
  let content: React.ReactNode;
  if (versionsFailed)
    content = (
      <ErrorState
        title={t("versionLoadError")}
        action={
          <Button
            prominence="secondary"
            onClick={() => void versions.refresh()}
          >
            {t("retry")}
          </Button>
        }
      />
    );
  else if (shown === undefined) content = <PageLoader />;
  else if (shown === null) content = <VersionNotFound fileId={file.id} />;
  else
    content = (
      <LibraryFileContent
        // Only a version that arrives live keeps the view and its scroll.
        followLive={followLive}
        highlight={highlight}
        fileName={file.name}
        askOnyxLink={askOnyxLink}
        mimeType={file.mime_type}
        storedFileId={shown.fileId}
        meta={meta}
      />
    );

  return (
    <Section gap={0} justifyContent="start" alignItems="stretch" height="full">
      <div className="contents" inert={covered}>
        <LibraryFileHeader
          trail={trail}
          myRootId={myRootId}
          chipRef={chipRef}
          newest={file.newest_version}
          olderVersion={olderVersion}
          onOpenVersions={() => drawer.open("versions")}
          askOnyxLink={isMobile ? undefined : askOnyxLink}
          menu={menu}
        />
      </div>
      <Section
        flexDirection="row"
        gap={0}
        justifyContent="start"
        alignItems="stretch"
        className="min-h-0 flex-1"
      >
        <Section
          grow={1}
          gap={0}
          justifyContent="start"
          alignItems="stretch"
          inert={covered}
          className="relative min-h-0 min-w-0"
        >
          <LibraryLiveNotice
            fileId={file.id}
            event={live.event}
            view={liveView}
            owner={viewer}
            marked={highlight !== null}
            restore={
              restoreBefore
                ? { version: restoreBefore.version, control: restore }
                : undefined
            }
            onDismiss={() => {
              live.dismiss();
              chipRef.current?.focus();
            }}
          />
          {olderVersion !== null && (
            <LibraryOlderVersionBar
              file={file}
              version={olderVersion}
              newest={newestKnown}
              restore={restore}
            />
          )}
          {content}
        </Section>
        <LibraryFileDrawer
          tab={drawer.tab}
          onTabChange={drawer.open}
          onClose={drawer.close}
          file={file}
          shown={shown}
          location={location}
          requestedVersion={requested}
          restore={restore}
          fullScreen={isMobile}
        />
      </Section>
      {itemActions.modals}
    </Section>
  );
}
