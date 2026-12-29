"use client";

import { useState } from "react";
import { useFormatter, useTranslations } from "next-intl";
import {
  Badge,
  Button,
  MessageCard,
  Tag,
  Text,
  useCreateModal,
} from "@opal/components";
import { ErrorState, Section } from "@opal/layouts";
import { IconLoader } from "@opal/loaders";
import { SvgBubbleText, SvgColumn, SvgEye, SvgHistory } from "@opal/icons";
import { useNavigation } from "@opal/navigation";
import { isLibraryTextFile, newestKnownVersion } from "@/lib/library/constants";
import {
  type LibraryVersionRestore,
  useLibraryViewer,
  useLibraryVersions,
} from "@/lib/library/hooks";
import { useLibraryVersionAuthor } from "@/lib/library/labelHooks";
import { libraryFileHref } from "@/lib/library/paths";
import type { LibraryFileView, LibraryVersionView } from "@/lib/library/types";
import { useAppPosition } from "@/lib/navigation/hooks";
import LibraryVersionCompare, {
  type ComparedVersion,
} from "@/sections/library/LibraryVersionCompare";

interface LibraryVersionsPanelProps {
  file: LibraryFileView;
  /** The `?version` in the URL, or null for the newest version. */
  requestedVersion: number | null;
  /** The page's restore, shared with its other restore controls. */
  restore: LibraryVersionRestore;
}

interface ComparePair {
  older: ComparedVersion;
  newer: ComparedVersion;
}

interface VersionRowProps {
  fileId: string;
  version: LibraryVersionView;
  newest: number;
  /** True for the version on screen. */
  shown: boolean;
  author: string;
  /** The version that Compare diffs with; null hides Compare. */
  compareWith: LibraryVersionView | null;
  onCompare: (other: LibraryVersionView) => void;
  restoreDisabled: boolean;
  onRestore: () => void;
}

function VersionRow({
  fileId,
  version,
  newest,
  shown,
  author,
  compareWith,
  onCompare,
  restoreDisabled,
  onRestore,
}: VersionRowProps) {
  const t = useTranslations("library.file.versions");
  const format = useFormatter();
  const navigation = useNavigation();
  const appPosition = useAppPosition();
  return (
    <Section
      data-testid="library-version-row"
      gap={1}
      alignItems="stretch"
      justifyContent="start"
      height="auto"
    >
      <Section flexDirection="row" justifyContent="start" gap={1} height="auto">
        <Text font="main-ui-action" color="text-04">
          {t("versionLabel", { version: version.version })}
        </Text>
        {version.version === newest && (
          <Badge title={t("newestBadge")} color="info" />
        )}
      </Section>
      {version.restored_from_version != null && (
        <Text as="p" font="secondary-body" color="text-04">
          {t("restoredFrom", { version: version.restored_from_version })}
        </Text>
      )}
      {version.reason && (
        <Text as="p" font="secondary-body" color="text-04" maxLines={2}>
          {version.reason}
        </Text>
      )}
      <Text as="p" font="secondary-body" color="text-03" maxLines={1}>
        {t("byline", {
          author,
          time: format.dateTime(new Date(version.created_at), {
            dateStyle: "medium",
            timeStyle: "short",
          }),
        })}
      </Text>
      <Section
        flexDirection="row"
        justifyContent="start"
        gap={2}
        wrap
        height="auto"
      >
        {shown ? (
          <Tag
            data-testid="library-version-shown"
            icon={SvgEye}
            title={t("shown")}
            tooltip={t("shownTooltip")}
          />
        ) : (
          <Button
            prominence="secondary"
            size="sm"
            aria-label={t("openAriaLabel", { version: version.version })}
            {...navigation.linkTo(
              libraryFileHref(
                fileId,
                version.version === newest ? null : version.version
              )
            )}
          >
            {t("open")}
          </Button>
        )}
        {compareWith && (
          <Button
            prominence="secondary"
            size="sm"
            icon={SvgColumn}
            aria-label={t("compare.ariaLabel", {
              version: version.version,
              other: compareWith.version,
            })}
            onClick={() => onCompare(compareWith)}
          >
            {t("compare.label")}
          </Button>
        )}
        {version.made_by_onyx && version.chat_id && (
          <Button
            prominence="secondary"
            size="sm"
            icon={SvgBubbleText}
            aria-label={t("openChatAriaLabel", { version: version.version })}
            {...appPosition.linkToChat(version.chat_id)}
          >
            {t("openChat")}
          </Button>
        )}
        {version.version !== newest && (
          <Button
            prominence="secondary"
            size="sm"
            icon={SvgHistory}
            disabled={restoreDisabled}
            aria-label={t("restore.ariaLabel", { version: version.version })}
            onClick={onRestore}
          >
            {t("restore.label")}
          </Button>
        )}
      </Section>
    </Section>
  );
}

/**
 * The Versions tab: each version with Open, or a Shown tag for the version on
 * screen, Compare for a text file, Open chat for a version that a chat the
 * viewer can read made, and Restore.
 */
export default function LibraryVersionsPanel({
  file,
  requestedVersion,
  restore: { busy, isStale, restore, reload },
}: LibraryVersionsPanelProps) {
  const t = useTranslations("library.file.versions");
  const author = useLibraryVersionAuthor(useLibraryViewer());
  const versions = useLibraryVersions(file.id);
  const newest = newestKnownVersion(file, versions.data);
  const shownVersion = requestedVersion ?? file.newest_version;
  const compareModal = useCreateModal();
  const [compared, setCompared] = useState<ComparePair | null>(null);
  const canCompare = isLibraryTextFile(file);

  /**
   * The version that `version` compares with: the one on screen, or the
   * newest one for the version on screen. Null when there is none.
   */
  function compareTarget(version: LibraryVersionView) {
    const other = version.version === shownVersion ? newest : shownVersion;
    if (other === version.version) return null;
    return versions.data?.find((v) => v.version === other) ?? null;
  }

  function openCompare(a: LibraryVersionView, b: LibraryVersionView) {
    const [older, newer] = a.version < b.version ? [a, b] : [b, a];
    setCompared({
      older: { version: older.version, fileId: older.file_id },
      newer: { version: newer.version, fileId: newer.file_id },
    });
    compareModal.toggle(true);
  }

  if (versions.error)
    return (
      <ErrorState
        title={t("loadError")}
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
  if (!versions.data)
    return (
      <Section height="auto" className="min-h-40">
        <IconLoader />
      </Section>
    );

  return (
    <Section
      data-testid="library-versions"
      gap={4}
      alignItems="stretch"
      justifyContent="start"
      height="auto"
    >
      {isStale && (
        <MessageCard
          variant="warning"
          title={t("stale.title")}
          description={t("stale.description")}
          rightChildren={
            <Button prominence="secondary" onClick={() => void reload()}>
              {t("stale.reload")}
            </Button>
          }
        />
      )}
      {versions.data.map((version) => (
        <VersionRow
          key={version.version}
          fileId={file.id}
          version={version}
          newest={newest}
          shown={version.version === shownVersion}
          author={author(version)}
          compareWith={canCompare ? compareTarget(version) : null}
          onCompare={(other) => openCompare(version, other)}
          restoreDisabled={busy || isStale}
          onRestore={() => void restore(version.version)}
        />
      ))}
      {compared && (
        <compareModal.Provider>
          <LibraryVersionCompare
            fileName={file.name}
            older={compared.older}
            newer={compared.newer}
          />
        </compareModal.Provider>
      )}
    </Section>
  );
}
