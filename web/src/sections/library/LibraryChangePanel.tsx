"use client";

import { useTranslations } from "next-intl";
import { Badge, Card, Text } from "@opal/components";
import { Section } from "@opal/layouts";
import {
  CHANGE_EXCERPT_MAX_LINES,
  changeExcerpts,
} from "@/lib/library/changeExcerpt";
import { summarizeChanges } from "@/lib/library/live/feed";
import type {
  ChangeKind,
  LibraryFileChangeView,
  UnitChange,
} from "@/lib/library/types";

const KIND_COLORS = {
  added: "success",
  removed: "error",
  changed: "info",
} as const satisfies Record<ChangeKind, string>;

interface UntrustedTextProps {
  /** Text from a file or an agent: shown as text, in its own direction. */
  text: string;
  maxLines: number;
  /** Keep the line breaks of the text (a unit before and after). */
  lines?: boolean;
}

export function UntrustedText({
  text,
  maxLines,
  lines = false,
}: UntrustedTextProps) {
  return (
    // `dir="auto"` isolates the text, so a direction mark in it stays inside.
    <div
      dir="auto"
      className={lines ? "min-w-0 whitespace-pre-wrap" : "min-w-0"}
    >
      <Text
        as="p"
        font={lines ? "secondary-mono" : "secondary-body"}
        color="text-04"
        wordWrap="wrap-anywhere"
        maxLines={maxLines}
        overflowTooltip
      >
        {text}
      </Text>
    </div>
  );
}

interface ChangeRowProps {
  change: UnitChange;
}

// The excerpt's lines, and a cut mark before and after them.
const EXCERPT_MAX_LINES = CHANGE_EXCERPT_MAX_LINES + 2;

function ChangeRow({ change }: ChangeRowProps) {
  const t = useTranslations("library.file.live.changes");
  const { before, after } = changeExcerpts(
    change.before ?? null,
    change.after ?? null
  );
  return (
    <Section
      data-testid="library-change-row"
      gap={1}
      alignItems="stretch"
      justifyContent="start"
      height="auto"
    >
      <Section flexDirection="row" justifyContent="start" gap={2} height="auto">
        <Badge
          title={t(`kind.${change.kind}`)}
          color={KIND_COLORS[change.kind]}
        />
        <UntrustedText text={change.label ?? change.key} maxLines={1} />
      </Section>
      {before !== null && (
        <>
          <Text as="p" font="secondary-action" color="text-03">
            {t("before")}
          </Text>
          <UntrustedText text={before} maxLines={EXCERPT_MAX_LINES} lines />
        </>
      )}
      {after !== null && (
        <>
          <Text as="p" font="secondary-action" color="text-03">
            {t("after")}
          </Text>
          <UntrustedText text={after} maxLines={EXCERPT_MAX_LINES} lines />
        </>
      )}
    </Section>
  );
}

interface LibraryChangePanelProps {
  version: number;
  change: LibraryFileChangeView;
}

/**
 * What one version changed. It reads only the change list, so it is the
 * same for each file format.
 */
export default function LibraryChangePanel({
  version,
  change,
}: LibraryChangePanelProps) {
  const t = useTranslations("library.file.live.changes");
  const { wholeFile, more } = summarizeChanges(change);
  return (
    <Card padding={2} border="solid">
      <Section
        data-testid="library-change-panel"
        gap={3}
        alignItems="stretch"
        justifyContent="start"
        height="auto"
        className="max-h-80 overflow-y-auto"
      >
        <Text as="p" font="main-ui-action">
          {t("title", { version })}
        </Text>
        {wholeFile ? (
          <Text as="p" font="secondary-body" color="text-03">
            {t("wholeFile")}
          </Text>
        ) : (
          change.changes.map((unit, index) => (
            // A removed and an added unit can have the same key.
            <ChangeRow key={`${index}:${unit.key}`} change={unit} />
          ))
        )}
        {more > 0 && (
          <Text as="p" font="secondary-body" color="text-03">
            {t("more", { count: more })}
          </Text>
        )}
      </Section>
    </Card>
  );
}
