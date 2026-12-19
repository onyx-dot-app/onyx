"use client";

import { useEffect, useRef, useState } from "react";
import { useFormatter, useTranslations } from "next-intl";
import { Button, Card, ProgressBar, Text } from "@opal/components";
import { usePublishedHeight } from "@opal/hooks";
import { Section } from "@opal/layouts";
import { SvgChevronDown, SvgChevronUp, SvgX } from "@opal/icons";
import {
  isUploadOpen,
  isUploadSettled,
  type UploadRow,
  type UploadRowState,
} from "@/sections/library/types";

interface StatusLine {
  text: string;
  color: "text-03" | "status-success-05" | "status-error-05";
}

type UploadTranslator = ReturnType<typeof useTranslations<"library.upload">>;

function statusLine(t: UploadTranslator, row: UploadRow): StatusLine {
  const state = row.state;
  switch (state.kind) {
    case "queued":
      return { text: t("status.queued"), color: "text-03" };
    case "uploading":
      return { text: t("status.uploading"), color: "text-03" };
    case "asking":
      return state.changed
        ? {
            text: t("status.stale", { version: state.existing.newest_version }),
            color: "text-03",
          }
        : { text: t("status.asking"), color: "text-03" };
    case "uploaded":
      if (state.replaced) {
        return { text: t("status.replaced"), color: "status-success-05" };
      }
      return state.file.name === row.name
        ? { text: t("status.uploaded"), color: "status-success-05" }
        : {
            text: t("status.uploadedAs", { name: state.file.name }),
            color: "status-success-05",
          };
    case "rejected":
      return { text: state.reason, color: "status-error-05" };
    case "failed":
      return { text: state.message, color: "status-error-05" };
    case "cancelled":
      return { text: t("status.cancelled"), color: "text-03" };
  }
}

type DoneCount = "uploaded" | "refused" | "failed" | "cancelled";

const DONE_COUNTS: readonly DoneCount[] = [
  "uploaded",
  "refused",
  "failed",
  "cancelled",
];

/** The title count a finished row adds to; null while it runs or asks. */
function doneCountOf(state: UploadRowState): DoneCount | null {
  switch (state.kind) {
    case "uploaded":
      return "uploaded";
    case "rejected":
      return "refused";
    case "failed":
      return "failed";
    case "cancelled":
      return "cancelled";
    default:
      return null;
  }
}

/** "5 uploaded, 1 refused, 2 cancelled": only uploaded rows count as done. */
function useDoneTitle(rows: UploadRow[]): string {
  const t = useTranslations("library.upload");
  const format = useFormatter();
  const counts = new Map<DoneCount, number>();
  for (const row of rows) {
    const done = doneCountOf(row.state);
    if (done) counts.set(done, (counts.get(done) ?? 0) + 1);
  }
  const parts = DONE_COUNTS.flatMap((done) => {
    const count = counts.get(done) ?? 0;
    return count > 0 ? [t(`title.${done}`, { count })] : [];
  });
  if (parts.length === 0) return t("trayLabel");
  return format.list(parts, { type: "unit", style: "short" });
}

interface UploadTrayRowProps {
  row: UploadRow;
  onCancel: (id: string) => void;
}

function UploadTrayRow({ row, onCancel }: UploadTrayRowProps) {
  const t = useTranslations("library.upload");
  const status = statusLine(t, row);

  return (
    <Section
      data-testid="library-upload-row"
      data-upload-row-id={row.id}
      gap={0.25}
      height="auto"
      alignItems="stretch"
    >
      <Section
        flexDirection="row"
        justifyContent="between"
        alignItems="center"
        gap={0.5}
        height="auto"
      >
        <Section gap={0} height="auto" alignItems="start">
          <Text
            as="p"
            font="main-ui-body"
            color="text-05"
            maxLines={1}
            overflowTooltip
          >
            {row.name}
          </Text>
          <Text as="p" font="secondary-body" color={status.color}>
            {status.text}
          </Text>
        </Section>
        {!isUploadSettled(row.state) && (
          <Button
            icon={SvgX}
            prominence="tertiary"
            size="sm"
            aria-label={t("cancelFile", { name: row.name })}
            tooltip={t("cancel")}
            onClick={() => onCancel(row.id)}
          />
        )}
      </Section>
      {row.state.kind === "uploading" && (
        <ProgressBar
          value={row.state.progress}
          max={1}
          aria-label={t("progress", { name: row.name })}
        />
      )}
    </Section>
  );
}

interface UploadTrayProps {
  rows: UploadRow[];
  onCancel: (id: string) => void;
  /** Removes the settled rows. */
  onClose: () => void;
}

/** The open tray's height, published on its parent for `UploadTraySpacer`. */
export const UPLOAD_TRAY_HEIGHT_VAR = "--library-upload-tray-height";

/** Each upload of the page with its progress and result. */
export default function UploadTray({
  rows,
  onCancel,
  onClose,
}: UploadTrayProps) {
  const t = useTranslations("library.upload");
  const [collapsed, setCollapsed] = useState(false);
  const listRef = useRef<HTMLDivElement>(null);
  const [tray, setTray] = useState<HTMLDivElement | null>(null);
  const doneTitle = useDoneTitle(rows);
  const running = rows.filter((row) => !isUploadSettled(row.state)).length;
  // Nothing to read past the title: every file went in under its own name.
  const allPlainUploads =
    rows.length > 0 &&
    rows.every(
      (row) =>
        row.state.kind === "uploaded" &&
        !row.state.replaced &&
        row.state.file.name === row.name
    );

  // New uploads open the tray; plain uploads fold it, so it does not cover
  // the page (and the table pager).
  useEffect(() => {
    if (running > 0) setCollapsed(false);
    else if (allPlainUploads) setCollapsed(true);
  }, [running, allPlainUploads]);

  // Follows the newest row that runs, asks or finished; waiting rows below it
  // stay out of view until they start.
  const followed = rows.findLast((row) => row.state.kind !== "queued");
  const followedId = followed?.id;
  const followedKind = followed?.state.kind;
  useEffect(() => {
    const list = listRef.current;
    if (!list || !followedId) return;
    const row = list.querySelector(`[data-upload-row-id="${followedId}"]`);
    if (!row) return;
    const listBox = list.getBoundingClientRect();
    const rowBox = row.getBoundingClientRect();
    if (rowBox.bottom > listBox.bottom)
      list.scrollTop += rowBox.bottom - listBox.bottom;
    else if (rowBox.top < listBox.top)
      list.scrollTop -= listBox.top - rowBox.top;
  }, [followedId, followedKind, collapsed]);

  usePublishedHeight(tray, UPLOAD_TRAY_HEIGHT_VAR);

  if (rows.length === 0) return null;
  // Finished rows, read out as they are added.
  const announced = rows.filter((row) => !isUploadOpen(row.state));

  return (
    // On a phone it sits above the floating account button.
    <div
      ref={setTray}
      className="fixed bottom-20 end-4 z-30 w-[min(24rem,calc(100vw-2rem))] sm:bottom-4"
    >
      <Card
        data-testid="library-upload-tray"
        role="region"
        aria-label={t("trayLabel")}
        padding={2}
        border="solid"
        shadow="md"
      >
        <Section gap={0.5} height="auto" alignItems="stretch">
          <Section
            flexDirection="row"
            justifyContent="between"
            alignItems="center"
            gap={0.5}
            height="auto"
          >
            <Text as="p" font="main-ui-action" color="text-05">
              {running > 0 ? t("title.running", { count: running }) : doneTitle}
            </Text>
            <Section flexDirection="row" width="fit" height="auto" gap={0.25}>
              <Button
                icon={collapsed ? SvgChevronUp : SvgChevronDown}
                prominence="tertiary"
                size="sm"
                aria-label={collapsed ? t("expand") : t("collapse")}
                aria-expanded={!collapsed}
                tooltip={collapsed ? t("expand") : t("collapse")}
                onClick={() => setCollapsed((current) => !current)}
              />
              {running === 0 && (
                <Button
                  icon={SvgX}
                  prominence="tertiary"
                  size="sm"
                  aria-label={t("close")}
                  tooltip={t("close")}
                  onClick={onClose}
                />
              )}
            </Section>
          </Section>
          {!collapsed && (
            <Section
              ref={listRef}
              gap={0.75}
              height="auto"
              alignItems="stretch"
              className="max-h-60 overflow-y-auto"
            >
              {rows.map((row) => (
                <UploadTrayRow key={row.id} row={row} onCancel={onCancel} />
              ))}
            </Section>
          )}
        </Section>
        <div className="sr-only" aria-live="polite">
          {announced.map((row) => (
            <Text as="p" key={row.id}>
              {t("announce", {
                name: row.name,
                status: statusLine(t, row).text,
              })}
            </Text>
          ))}
        </div>
      </Card>
    </div>
  );
}
