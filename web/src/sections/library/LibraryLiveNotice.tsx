"use client";

import { useState } from "react";
import { useFormatter, useTranslations } from "next-intl";
import { Button, Card, Text } from "@opal/components";
import { Section } from "@opal/layouts";
import { SvgHistory, SvgInfo, SvgSparkle, SvgX } from "@opal/icons";
import { useNavigation } from "@opal/navigation";
import { cn } from "@opal/utils";
import {
  type LibraryVersionRestore,
  useLibraryLiveLine,
} from "@/lib/library/hooks";
import {
  summarizeChanges,
  type LibraryLiveEvent,
  type LiveView,
} from "@/lib/library/live/feed";
import { libraryFileHref } from "@/lib/library/paths";
import type {
  ChangeKind,
  LibraryFeedEntryView,
  LibraryOwner,
} from "@/lib/library/types";
import LibraryChangePanel, {
  UntrustedText,
} from "@/sections/library/LibraryChangePanel";

const ICON_PX = 16;

const LEGEND_KINDS = ["added", "changed", "removed"] as const;

const LEGEND_BARS = {
  added: "bg-status-success-05",
  changed: "bg-status-info-05",
  removed: "bg-status-error-02",
} as const satisfies Record<ChangeKind, string>;

/** What the colors of the change marks in the file mean. */
function MarksLegend() {
  const t = useTranslations("library.file.live");
  return (
    <Section
      data-testid="library-live-legend"
      flexDirection="row"
      justifyContent="start"
      gap={3}
      wrap
      height="auto"
    >
      <Text font="secondary-body" color="text-03">
        {t("legend")}
      </Text>
      {LEGEND_KINDS.map((kind) => (
        <Section
          key={kind}
          flexDirection="row"
          justifyContent="start"
          gap={1}
          width="fit"
          height="auto"
        >
          <span
            aria-hidden
            className={cn("h-3 w-1 shrink-0 rounded-full", LEGEND_BARS[kind])}
          />
          <Text font="secondary-body" color="text-04">
            {t(`changes.kind.${kind}`)}
          </Text>
        </Section>
      ))}
    </Section>
  );
}

/** What the notice restores: the version before the change. */
interface LiveRestore {
  version: number;
  /** The page's restore, shared with its other restore controls. */
  control: LibraryVersionRestore;
}

/** Restore of the version before the change. */
function RestoreBefore({
  version,
  control: { busy, isStale, restore, reload },
}: LiveRestore) {
  const t = useTranslations("library.file.live");
  const tVersions = useTranslations("library.file.versions");
  if (isStale)
    return (
      <Button prominence="secondary" size="md" onClick={() => void reload()}>
        {tVersions("stale.reload")}
      </Button>
    );
  return (
    <Button
      prominence="secondary"
      size="md"
      icon={SvgHistory}
      disabled={busy}
      aria-label={t("restoreAriaLabel", { version })}
      onClick={() => void restore(version)}
    >
      {t("restore", { version })}
    </Button>
  );
}

interface LibraryLiveNoticeProps {
  fileId: string;
  event: LibraryLiveEvent | null;
  view: LiveView;
  /** Closes the notice; the page moves the focus. */
  onDismiss: () => void;
  /** The file's owner, named for a version that Onyx saved for no one. */
  owner?: LibraryOwner;
  /** The version before the change, when the page can restore it. */
  restore?: LiveRestore;
  /** True while the file shows the change marks: the notice explains them. */
  marked?: boolean;
}

/**
 * The live status of an open file: what the version that arrived changed, or
 * a link to the newest version. It floats over the document, so the document
 * does not move. The status region is always there and holds only the text,
 * so a screen reader announces it.
 */
export default function LibraryLiveNotice({
  fileId,
  event,
  view,
  onDismiss,
  owner,
  restore,
  marked = false,
}: LibraryLiveNoticeProps) {
  const t = useTranslations("library.file.live");
  const tFile = useTranslations("library.file");
  const format = useFormatter();
  const navigation = useNavigation();
  const lineOf = useLibraryLiveLine(owner);
  const [openVersion, setOpenVersion] = useState<number | null>(null);

  const shown = view === "none" ? null : event;
  const entry = shown?.entry;
  const change = entry?.change ?? null;
  const hasList =
    change !== null &&
    change.changes.length > 0 &&
    !summarizeChanges(change).wholeFile;
  const listOpen =
    view === "changed" &&
    hasList &&
    entry !== undefined &&
    openVersion === entry.version;
  const Icon = entry?.made_by_onyx ? SvgSparkle : SvgInfo;

  return (
    <div
      data-testid="library-live-notice"
      className="pointer-events-none absolute inset-x-0 bottom-0 z-10"
    >
      <Section
        flexDirection="row"
        justifyContent="end"
        height="auto"
        padding={4}
      >
        <Section
          gap={1}
          alignItems="stretch"
          justifyContent="start"
          height="auto"
          className={
            shown ? "pointer-events-auto max-w-[28rem] shadow-02" : undefined
          }
        >
          {listOpen && change && entry && (
            <LibraryChangePanel version={entry.version} change={change} />
          )}
          <Card
            color={shown ? "status-info-00" : "transparent"}
            border={shown ? "solid" : "none"}
            borderColor="info"
            padding={shown ? 2 : 0}
            rounding={4}
          >
            <Section
              flexDirection="row"
              alignItems="start"
              justifyContent="between"
              gap={2}
              height="auto"
            >
              {shown && (
                <Icon size={ICON_PX} className="shrink-0 text-text-04" />
              )}
              <Section
                alignItems="stretch"
                justifyContent="start"
                gap={1}
                height="auto"
                grow={1}
                className="min-w-0"
              >
                <div
                  role="status"
                  aria-live="polite"
                  data-testid="library-live-status"
                >
                  {view === "changed" && shown && entry && (
                    <>
                      <Text as="p" font="main-ui-action" color="text-05">
                        {lineOf(entry)}
                      </Text>
                      {change?.purpose && (
                        <UntrustedText text={change.purpose} maxLines={3} />
                      )}
                      {shown.arrived > 1 && (
                        <Text as="p" font="secondary-body" color="text-03">
                          {t("arrived", { count: shown.arrived })}
                        </Text>
                      )}
                    </>
                  )}
                  {view === "newerExists" && (
                    <Text as="p" font="main-ui-action" color="text-05">
                      {t("newer")}
                    </Text>
                  )}
                </div>
                {view === "changed" && entry && (
                  <Text
                    as="p"
                    data-testid="library-live-version"
                    font="secondary-body"
                    color="text-03"
                  >
                    {t("versionTime", {
                      version: entry.version,
                      time: format.dateTime(new Date(entry.created_at), {
                        dateStyle: "medium",
                        timeStyle: "short",
                      }),
                    })}
                  </Text>
                )}
                {view === "changed" && marked && <MarksLegend />}
                {shown && (
                  <Section
                    flexDirection="row"
                    justifyContent="start"
                    gap={1}
                    wrap
                    height="auto"
                  >
                    {view === "changed" && restore && (
                      <RestoreBefore {...restore} />
                    )}
                    {view === "changed" && hasList && entry && (
                      <Button
                        prominence="secondary"
                        size="md"
                        aria-expanded={listOpen}
                        onClick={() =>
                          setOpenVersion(listOpen ? null : entry.version)
                        }
                      >
                        {listOpen ? t("hideChanges") : t("showChanges")}
                      </Button>
                    )}
                    {view === "newerExists" && (
                      <Button
                        prominence="secondary"
                        size="md"
                        {...navigation.linkTo(libraryFileHref(fileId))}
                      >
                        {tFile("versionNotFound.openNewest")}
                      </Button>
                    )}
                  </Section>
                )}
              </Section>
              {shown && (
                <Button
                  prominence="tertiary"
                  size="md"
                  icon={SvgX}
                  tooltip={t("dismiss")}
                  aria-label={t("dismiss")}
                  onClick={onDismiss}
                />
              )}
            </Section>
          </Card>
        </Section>
      </Section>
    </div>
  );
}
