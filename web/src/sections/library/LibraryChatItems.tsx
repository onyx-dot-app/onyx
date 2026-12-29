"use client";

import { useState, type ReactNode } from "react";
import { useTranslations } from "next-intl";
import {
  AttachmentItemButton,
  Button,
  Card,
  Text,
  Tooltip,
} from "@opal/components";
import {
  SvgArrowUpRight,
  SvgFileText,
  SvgFolder,
  SvgFolderIn,
  SvgFolderOpen,
} from "@opal/icons";
import { Section, toast } from "@opal/layouts";
import { escapeMarkdown, markdown } from "@opal/utils";
import { useNavigation } from "@opal/navigation";
import { stripBidiControls } from "@onyx-ai/shared/utils";
import { AttachmentChip } from "@/sections/cards/FileCard";
import { publishedFilePath } from "@/lib/chat/publishedFiles";
import type { PublishedFile } from "@/app/app/services/streamingModels";
import { useFormatBytes } from "@/hooks/useFormatBytes";
import { getFileIcon } from "@/lib/utils";
import {
  useLibraryDrives,
  useLibraryFolder,
  useOpenLibraryItem,
  usePrefetchLibraryFilePage,
} from "@/lib/library/hooks";
import { useChatArtifact } from "@/lib/chat/hooks";
import { useSettings } from "@/lib/settings/hooks";
import type { ChatArtifactFile } from "@/lib/chat/publishedFiles";
import { fetchErrorDetail } from "@/lib/fetcher";
import { revalidateLibrary, saveToLibrary } from "@/lib/library/api";
import { isUuid } from "@/lib/uuid";
import { useLibraryCrumbs } from "@/lib/library/labelHooks";
import { libraryFileHref } from "@/lib/library/paths";
import type { LibraryCrumb, LibraryFileView } from "@/lib/library/types";
import type { LibraryMention } from "@/lib/chat/types";
import { libraryMentionTarget } from "@/lib/chat/mentions";

// A name's extension as a type label, only when it is ASCII letters and
// digits once bidi controls are stripped: the model chose the name, and other
// characters could reorder the description's line
function fileTypeLabel(fileName: string): string {
  const name = stripBidiControls(fileName);
  const dot = name.lastIndexOf(".");
  const extension = dot > 0 ? name.slice(dot + 1) : "";
  return /^[a-z0-9]+$/i.test(extension) ? extension.toUpperCase() : "";
}

/**
 * A chat file's newest version from the artifact route: undefined while the
 * read runs or after it failed. An id that is not a UUID reads nothing.
 */
function useArtifactOf(
  file: Pick<PublishedFile, "artifact_id">
): ChatArtifactFile | undefined {
  const id = file.artifact_id;
  // SWR keeps the last data after a failed read, such as of a deleted file.
  const { data, error } = useChatArtifact(id && isUuid(id) ? id : null, null, {
    cachedFirst: true,
  });
  return error ? undefined : data;
}

/**
 * The Library file of a chat file: null for a file that only its chat holds,
 * or while the read runs or failed (the card then shows what the chat holds).
 */
function useLibraryFileOf(
  file: Pick<PublishedFile, "artifact_id">
): LibraryFileView | null {
  return useArtifactOf(file)?.library ?? null;
}

/** Folders, root first, as one line: "My files › Plans". Empty with no
 * folders. */
function useLibraryLocation(crumbs: LibraryCrumb[] | undefined): string {
  const drives = useLibraryDrives(crumbs !== undefined);
  const { locationOf } = useLibraryCrumbs(drives.root?.id ?? null);
  return crumbs ? stripBidiControls(locationOf(crumbs)) : "";
}

interface PanelFileLocationProps {
  file: PublishedFile;
}

/**
 * Where a panel's file is: a Library file's folders and name, as
 * "My files › Plans › plan.md"; else its path in the chat.
 */
export function PanelFileLocation({ file }: PanelFileLocationProps) {
  const tDetails = useTranslations("library.file.details");
  const library = useLibraryFileOf(file);
  const location = useLibraryLocation(library?.breadcrumb);
  const text = library
    ? [location, stripBidiControls(library.name)]
        .filter(Boolean)
        .join(tDetails("locationSeparator"))
    : publishedFilePath(file);
  return (
    <Tooltip tooltip={text} side="bottom">
      <div className="min-w-0 flex-1" data-testid="url-text-wrapper">
        <Text as="p" font="main-ui-body" color="text-03" maxLines={1}>
          {text}
        </Text>
      </div>
    </Tooltip>
  );
}

interface OpenInLibraryButtonProps {
  file: Pick<PublishedFile, "artifact_id">;
  /** The version to open; none opens the newest. */
  version?: number | null;
}

/**
 * "Open in Library" for a chat file in the Library that the user can read;
 * nothing for any other file. The page loads ahead when the person points
 * at the button.
 */
export function OpenInLibraryButton({
  file,
  version,
}: OpenInLibraryButtonProps) {
  const t = useTranslations("chat.publishedFiles");
  const navigation = useNavigation();
  const library = useLibraryFileOf(file);
  const prefetch = usePrefetchLibraryFilePage();
  if (!library) return null;
  return (
    <Button
      {...navigation.linkTo(libraryFileHref(library.id, version))}
      onPointerEnter={() => prefetch(library.id)}
      onFocus={() => prefetch(library.id)}
      aria-label={t("card.openInLibrary.tooltip")}
      prominence="tertiary"
      size="md"
      icon={SvgFolderOpen}
      tooltip={t("card.openInLibrary.tooltip")}
    />
  );
}

interface SaveToLibraryButtonProps {
  file: Pick<PublishedFile, "artifact_id">;
}

/**
 * "Save to Library" for a file that only the user's own chat holds; nothing
 * for any other file, or when the deployment has no Library. The save puts the file at the top of My files. The
 * file's reads then show it as a Library file, so "Open in Library" replaces
 * this button.
 */
export function SaveToLibraryButton({ file }: SaveToLibraryButtonProps) {
  const t = useTranslations("chat.publishedFiles");
  const navigation = useNavigation();
  const artifact = useArtifactOf(file);
  const { library_enabled: libraryEnabled } = useSettings();
  const [saving, setSaving] = useState(false);
  const fileId = artifact?.artifact_id;
  if (
    !libraryEnabled ||
    !artifact ||
    !fileId ||
    artifact.library ||
    artifact.access !== "owner"
  )
    return null;

  const save = async () => {
    setSaving(true);
    try {
      const saved = await saveToLibrary(fileId);
      await revalidateLibrary([fileId]);
      const toastId = toast.success(
        t("card.saveToLibrary.saved", { name: stripBidiControls(saved.name) }),
        {
          action: {
            icon: SvgArrowUpRight,
            label: t("card.openInLibrary.tooltip"),
            onClick: () => {
              toast.dismiss(toastId);
              navigation.go(libraryFileHref(saved.id));
            },
          },
        }
      );
    } catch (caught) {
      toast.error(fetchErrorDetail(caught) ?? t("card.saveToLibrary.error"));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Button
      onClick={() => void save()}
      disabled={saving}
      aria-label={t("card.saveToLibrary.tooltip")}
      prominence="tertiary"
      size="md"
      icon={SvgFolderIn}
      tooltip={t("card.saveToLibrary.tooltip")}
    />
  );
}

interface LibraryFileCardProps {
  /** The chat file's artifact id; a Library file shows what the Library
   * holds now. */
  artifactId: string | null;
  /** The title while the file loads, or for a file not in the Library. */
  title: string;
  /** The name that gives the icon and type while the file loads. */
  fileName: string;
  /** What goes before the type and size of a file not in the Library, as
   * markdown, such as its path in the chat. */
  place?: string;
  size?: number | null;
  onOpen: () => void;
  /** Buttons after "Open in Library" or "Save to Library", such as a
   * download. */
  actions?: ReactNode;
}

/**
 * The card of a chat file. A file in the Library shows its current name,
 * folder, type and size, and links to its file page; else the card shows
 * what the chat holds, and the chat's owner can save it to the Library.
 */
export function LibraryFileCard({
  artifactId,
  title,
  fileName,
  place: fallbackPlace = "",
  size,
  onOpen,
  actions,
}: LibraryFileCardProps) {
  const t = useTranslations("chat.publishedFiles");
  const formatBytes = useFormatBytes();
  const library = useLibraryFileOf({ artifact_id: artifactId });
  const prefetch = usePrefetchLibraryFilePage();
  // The first point at the card loads the Library page ahead of a click.
  const prefetchPage = library ? () => prefetch(library.id) : undefined;
  const location = useLibraryLocation(library?.breadcrumb);

  const name = stripBidiControls(library?.name ?? fileName);
  // The location is escaped text, and the path's code span is an LTR
  // isolate: neither can reorder the type and size.
  const place = location ? escapeMarkdown(location) : fallbackPlace;
  // The size is of the file that the card opens and downloads.
  const bytes = size ?? library?.size;

  return (
    <Card padding={0}>
      <AttachmentItemButton
        border
        icon={getFileIcon(name)}
        title={library ? name : title}
        description={markdown(
          [place, fileTypeLabel(name), bytes != null ? formatBytes(bytes) : ""]
            .filter(Boolean)
            .join(" · ")
        )}
        // A long location wraps, so a phone still shows the type and size.
        descriptionMaxLines={2}
        aria-label={t("card.preview.ariaLabel", { name })}
        onClick={onOpen}
        onPointerEnter={prefetchPage}
        onFocus={prefetchPage}
        rightChildren={
          <Section flexDirection="row" gap={0} width="fit" height="fit">
            <OpenInLibraryButton file={{ artifact_id: artifactId }} />
            <SaveToLibraryButton file={{ artifact_id: artifactId }} />
            {actions}
          </Section>
        }
      />
    </Card>
  );
}

interface LibraryFolderCardProps {
  folderId: string;
  /** The name while the folder loads, or when the user cannot read it. */
  name: string;
  onOpen: () => void;
}

/** A Library folder's card, in the shape of `LibraryFileCard`: its current
 * name and the folder it is in. */
function LibraryFolderCard({
  folderId,
  name: fallbackName,
  onOpen,
}: LibraryFolderCardProps) {
  const t = useTranslations("chat.publishedFiles");
  const tCards = useTranslations("cards");
  const folder = useLibraryFolder(folderId).data;
  const location = useLibraryLocation(folder?.breadcrumb.slice(0, -1));
  const name = stripBidiControls(folder?.name ?? fallbackName);
  return (
    <Card padding={0}>
      <AttachmentItemButton
        border
        icon={SvgFolder}
        title={name}
        description={markdown(
          [
            escapeMarkdown(location),
            escapeMarkdown(tCards("file.folder.description")),
          ]
            .filter(Boolean)
            .join(" · ")
        )}
        descriptionMaxLines={2}
        aria-label={t("card.preview.ariaLabel", { name })}
        onClick={onOpen}
      />
    </Card>
  );
}

interface LibraryAttachmentCardProps {
  attachment: LibraryMention;
}

/** The card of a Library file or folder attached to a sent message. A click
 * opens it in the chat's panel, or goes to its Library page. */
export function LibraryAttachmentCard({
  attachment,
}: LibraryAttachmentCardProps) {
  const openLibraryItem = useOpenLibraryItem();
  if (attachment.type === "library_folder")
    return (
      <LibraryFolderCard
        folderId={attachment.folder_id}
        name={attachment.name ?? ""}
        onOpen={() => openLibraryItem(libraryMentionTarget(attachment))}
      />
    );
  const name = attachment.name ?? "";
  return (
    <LibraryFileCard
      artifactId={attachment.artifact_id}
      title={stripBidiControls(name)}
      fileName={name}
      onOpen={() => openLibraryItem(libraryMentionTarget(attachment))}
    />
  );
}

interface LibraryAttachmentChipProps {
  attachment: LibraryMention;
  onOpen?: () => void;
  onRemove?: () => void;
}

/** The composer's chip of an attached Library file or folder, with its
 * current name. */
export function LibraryAttachmentChip({
  attachment,
  onOpen,
  onRemove,
}: LibraryAttachmentChipProps) {
  const t = useTranslations("cards");
  const isFolder = attachment.type === "library_folder";
  const file = useLibraryFileOf({
    artifact_id: isFolder ? null : attachment.artifact_id,
  });
  const folder = useLibraryFolder(isFolder ? attachment.folder_id : null).data;
  const name = stripBidiControls(
    file?.name ?? folder?.name ?? attachment.name ?? ""
  );
  return (
    <AttachmentChip
      icon={isFolder ? SvgFolder : SvgFileText}
      title={name}
      description={
        isFolder ? t("file.folder.description") : fileTypeLabel(name)
      }
      onOpen={onOpen}
      onRemove={onRemove}
    />
  );
}
