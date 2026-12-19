"use client";

import { useId } from "react";
import { useTranslations } from "next-intl";
import { SelectCard, Text } from "@opal/components";
import { CardGrid, Content, Section } from "@opal/layouts";
import { useNavigation } from "@opal/navigation";
import { useLibrarySuggested } from "@/lib/library/hooks";
import { useLibraryRowPlaces } from "@/lib/library/labelHooks";
import { libraryFileHref } from "@/lib/library/paths";
import type { LibraryChild } from "@/lib/library/types";
import { getFileIcon } from "@/lib/utils";
import LibraryFileHero, {
  libraryFileHeroOf,
} from "@/sections/library/LibraryFileHero";

const PREVIEW_ICON_PX = 40;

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
  return (
    <SelectCard
      role="button"
      tabIndex={0}
      aria-label={t("openSuggested", { name: row.name })}
      data-testid="library-suggested-card"
      state="empty"
      border="solid"
      padding={0}
      rounding={3}
      onClick={onOpen}
    >
      <Section height="auto" gap={0} alignItems="stretch">
        <Section
          height="auto"
          className="aspect-[3/1] overflow-hidden md:aspect-[2/1] border-b border-border-01 bg-background-tint-02"
        >
          <SuggestedPreview row={row} />
        </Section>
        <Section height="auto" alignItems="stretch" padding={3}>
          <Content
            font="main-ui-action"
            icon={getFileIcon(row.name)}
            title={row.name}
            titleMaxLines={1}
            description={subtitle}
            descriptionMaxLines={1}
          />
        </Section>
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
  const { subtitleOf } = useLibraryRowPlaces(myRootId);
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
        <CardGrid columns="one-to-three" gap={4}>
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
