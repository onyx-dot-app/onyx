"use client";

import { useId } from "react";
import { useTranslations } from "next-intl";
import { SelectCard, Text } from "@opal/components";
import { CardGrid, Section } from "@opal/layouts";
import { useNavigation } from "@opal/navigation";
import { useLibrarySuggested } from "@/lib/library/hooks";
import { useLibraryRowLabels } from "@/lib/library/labelHooks";
import { libraryFileHref } from "@/lib/library/paths";
import type { LibraryChild } from "@/lib/library/types";
import { getFileIcon } from "@/lib/utils";
import LibraryFileHero, {
  libraryFileHeroOf,
} from "@/sections/library/LibraryFileHero";

const PREVIEW_ICON_PX = 64;

// The preview is drawn at four times the thumbnail's size and scaled down, so
// a document keeps the look of a page.
const THUMBNAIL_CLASS =
  "relative h-11 w-14 shrink-0 overflow-hidden rounded-08 border border-border-01 bg-background-tint-02";
const PREVIEW_CLASS =
  "absolute start-0 top-0 h-44 w-56 origin-top-left scale-25 rtl:origin-top-right";

interface SuggestedPreviewProps {
  row: LibraryChild;
}

/** The file's hero, else its type icon on a plain panel. */
function SuggestedPreview({ row }: SuggestedPreviewProps) {
  const file = libraryFileHeroOf(row);
  if (file) return <LibraryFileHero file={file} />;
  const Icon = getFileIcon(row.name);
  return (
    <Section height="full">
      <Icon size={PREVIEW_ICON_PX} className="text-text-02" />
    </Section>
  );
}

interface SuggestedCardProps {
  row: LibraryChild;
  subtitle: string;
  onOpen: () => void;
}

function SuggestedCard({ row, subtitle, onOpen }: SuggestedCardProps) {
  const t = useTranslations("library.home");
  const subtitleId = useId();
  return (
    <SelectCard
      role="button"
      tabIndex={0}
      aria-label={t("openSuggested", { name: row.name })}
      aria-describedby={subtitleId}
      data-testid="library-suggested-card"
      state="empty"
      border="solid"
      padding={2}
      rounding={3}
      onClick={onOpen}
    >
      <Section flexDirection="row" justifyContent="start" gap={3} height="auto">
        <div className={THUMBNAIL_CLASS} aria-hidden>
          <div className={PREVIEW_CLASS}>
            <SuggestedPreview row={row} />
          </div>
        </div>
        <div className="min-w-0 flex-1">
          <Text
            as="p"
            font="main-ui-action"
            color="text-04"
            maxLines={1}
            overflowTooltip
          >
            {row.name}
          </Text>
          <div id={subtitleId}>
            <Text
              as="p"
              font="secondary-body"
              color="text-03"
              maxLines={1}
              overflowTooltip
            >
              {subtitle}
            </Text>
          </div>
        </div>
      </Section>
    </SelectCard>
  );
}

interface LibrarySuggestedProps {
  myRootId: string | null;
}

/**
 * Up to three files that changed lately; hidden when there are none.
 */
export default function LibrarySuggested({ myRootId }: LibrarySuggestedProps) {
  const t = useTranslations("library.home");
  const navigation = useNavigation();
  const suggested = useLibrarySuggested();
  const { subtitleOf } = useLibraryRowLabels(myRootId);
  const headingId = useId();
  const rows = suggested.data ?? [];

  // Nothing shows until the first answer, so an empty answer moves nothing.
  if (!suggested.error && rows.length === 0) return null;

  return (
    <Section
      role="region"
      aria-labelledby={headingId}
      height="auto"
      alignItems="stretch"
      gap={2}
      data-testid="library-suggested"
    >
      <Text id={headingId} as="h2" font="main-ui-action" color="text-03">
        {t("suggested")}
      </Text>
      {suggested.error ? (
        <Text as="p" font="secondary-body" color="text-03">
          {t("suggestedError")}
        </Text>
      ) : (
        <CardGrid columns="one-to-three" gap={3}>
          {rows.map((row) => (
            <SuggestedCard
              key={row.id}
              row={row}
              subtitle={subtitleOf(row)}
              onOpen={() => navigation.go(libraryFileHref(row.id))}
            />
          ))}
        </CardGrid>
      )}
    </Section>
  );
}
