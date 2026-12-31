"use client";

import { useId, useState } from "react";
import { useFormatter, useTranslations } from "next-intl";
import {
  Button,
  MessageCard,
  Tag,
  Text,
  useCreateModal,
} from "@opal/components";
import { ErrorState, Section } from "@opal/layouts";
import { IconLoader } from "@opal/loaders";
import { SvgBubbleText, SvgColumn, SvgEye, SvgHistory } from "@opal/icons";
import { Hoverable } from "@opal/core";
import { NavLink } from "@opal/navigation";
import { cn } from "@opal/utils";
import { isLibraryTextFile, newestKnownVersion } from "@/lib/library/constants";
import {
  type LibraryVersionRestore,
  useLibraryViewer,
  useLibraryVersions,
} from "@/lib/library/hooks";
import {
  useLibraryDayLabel,
  useLibraryVersionAuthor,
} from "@/lib/library/labelHooks";
import { libraryFileHref } from "@/lib/library/paths";
import type { LibraryFileView, LibraryVersionView } from "@/lib/library/types";
import { useAppPosition } from "@/lib/navigation/hooks";
import LibraryVersionCompare, {
  type ComparedVersion,
} from "@/sections/library/LibraryVersionCompare";

const HOVER_GROUP = "library-version-row";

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

/**
 * One version on one line. The row is a link to the version; its actions
 * show on hover and focus, and always on a touch screen.
 */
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
  const appPosition = useAppPosition();
  const summaryId = useId();
  const compareLabel =
    compareWith &&
    t("compare.ariaLabel", {
      version: version.version,
      other: compareWith.version,
    });
  // The link holds the text, so a cut name or reason keeps its tooltip.
  const summary = (
    <>
      <Section
        flexDirection="row"
        justifyContent="start"
        gap={2}
        height="auto"
        className="min-h-7"
      >
        <div className="min-w-7 shrink-0">
          <Text font="main-ui-action" color="text-04">
            {t("versionLabel", { version: version.version })}
          </Text>
        </div>
        <div className="min-w-0 flex-1">
          <Text
            as="p"
            font="main-ui-body"
            color="text-04"
            maxLines={1}
            overflowTooltip
          >
            {version.restored_from_version != null
              ? t("restoredFrom", { version: version.restored_from_version })
              : author}
          </Text>
        </div>
        <div className="shrink-0">
          <Text font="secondary-body" color="text-03">
            {format.dateTime(new Date(version.created_at), {
              timeStyle: "short",
            })}
          </Text>
        </div>
      </Section>
      {version.reason && (
        <Text
          as="p"
          font="secondary-body"
          color="text-03"
          maxLines={1}
          overflowTooltip
        >
          {version.reason}
        </Text>
      )}
    </>
  );
  return (
    <Hoverable.Root group={HOVER_GROUP}>
      <div
        data-testid="library-version-row"
        className={cn(
          "rounded-08 pe-2 transition-colors",
          shown ? "bg-action-selection-01" : "hover:bg-background-tint-02"
        )}
      >
        <Section flexDirection="row" gap={2} height="auto">
          {shown ? (
            <div className="min-w-0 flex-1 py-1 ps-2">{summary}</div>
          ) : (
            <NavLink
              href={libraryFileHref(
                fileId,
                version.version === newest ? null : version.version
              )}
              aria-label={t("openAriaLabel", { version: version.version })}
              aria-describedby={summaryId}
              className="min-w-0 flex-1 rounded-08 py-1 ps-2 outline-none focus-visible:ring-2 focus-visible:ring-border-04"
            >
              <div id={summaryId}>{summary}</div>
            </NavLink>
          )}
          <div className="shrink-0">
            <Hoverable.Item group={HOVER_GROUP} variant="appear-on-hover">
              <Section
                flexDirection="row"
                justifyContent="end"
                gap={0}
                width="fit"
                height="auto"
              >
                {compareWith && compareLabel && (
                  <Button
                    prominence="tertiary"
                    size="sm"
                    icon={SvgColumn}
                    aria-label={compareLabel}
                    tooltip={compareLabel}
                    onClick={() => onCompare(compareWith)}
                  />
                )}
                {version.made_by_onyx && version.chat_id && (
                  <Button
                    prominence="tertiary"
                    size="sm"
                    icon={SvgBubbleText}
                    aria-label={t("openChatAriaLabel", {
                      version: version.version,
                    })}
                    tooltip={t("openChat")}
                    {...appPosition.linkToChat(version.chat_id)}
                  />
                )}
                {version.version !== newest && (
                  <Button
                    prominence="tertiary"
                    size="sm"
                    icon={SvgHistory}
                    disabled={restoreDisabled}
                    aria-label={t("restore.ariaLabel", {
                      version: version.version,
                    })}
                    tooltip={t("restore.label")}
                    onClick={onRestore}
                  />
                )}
              </Section>
            </Hoverable.Item>
          </div>
          {shown && (
            <Tag
              data-testid="library-version-shown"
              icon={SvgEye}
              title={t("shown")}
              tooltip={t("shownTooltip")}
            />
          )}
        </Section>
      </div>
    </Hoverable.Root>
  );
}

interface VersionDay {
  label: string;
  versions: LibraryVersionView[];
}

/** The versions, newest first, in runs of the same day. */
function groupByDay(
  versions: LibraryVersionView[],
  dayLabel: (at: string) => string
): VersionDay[] {
  const days: VersionDay[] = [];
  for (const version of versions) {
    const label = dayLabel(version.created_at);
    const last = days.at(-1);
    if (last?.label === label) last.versions.push(version);
    else days.push({ label, versions: [version] });
  }
  return days;
}

/**
 * The Versions tab: a short list by day. A row opens its version; the version
 * on screen has a Shown tag. A row also has Compare for a text file, Open chat
 * for a version that a chat the viewer can read made, and Restore.
 */
export default function LibraryVersionsPanel({
  file,
  requestedVersion,
  restore: { busy, isStale, restore, reload },
}: LibraryVersionsPanelProps) {
  const t = useTranslations("library.file.versions");
  const author = useLibraryVersionAuthor(useLibraryViewer());
  const dayLabel = useLibraryDayLabel();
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
      {groupByDay(versions.data, dayLabel).map((day) => (
        <Section
          key={day.versions[0]?.version}
          gap={0.5}
          alignItems="stretch"
          height="auto"
        >
          <div className="px-2">
            <Text as="p" font="secondary-action" color="text-03">
              {day.label}
            </Text>
          </div>
          {day.versions.map((version) => (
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
        </Section>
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
