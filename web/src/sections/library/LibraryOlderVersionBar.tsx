"use client";

import { useTranslations } from "next-intl";
import { Button, MessageCard } from "@opal/components";
import { Section } from "@opal/layouts";
import { SvgArrowUpRight, SvgClock, SvgHistory } from "@opal/icons";
import { useNavigation } from "@opal/navigation";
import type { LibraryVersionRestore } from "@/lib/library/hooks";
import { libraryFileHref } from "@/lib/library/paths";
import type { LibraryFileView } from "@/lib/library/types";

interface LibraryOlderVersionBarProps {
  file: LibraryFileView;
  /** The older version on screen. */
  version: number;
  /** The newest version the page knows (`newestKnownVersion`). */
  newest: number;
  /** The page's restore, shared with its other restore controls. */
  restore: LibraryVersionRestore;
}

/**
 * Above an older version: which version shows, with Restore this version
 * and Open newest.
 */
export default function LibraryOlderVersionBar({
  file,
  version,
  newest,
  restore: { busy, isStale, restore, reload },
}: LibraryOlderVersionBarProps) {
  const t = useTranslations("library.file.olderVersion");
  const tVersions = useTranslations("library.file.versions");
  const navigation = useNavigation();

  return (
    <Section
      data-testid="library-older-version"
      height="auto"
      alignItems="stretch"
      padding={[2, 4]}
    >
      <MessageCard
        variant="warning"
        icon={SvgClock}
        outerPadding={1}
        innerPadding={1}
        title={t("title", { version, newest })}
        description={isStale ? tVersions("stale.description") : undefined}
        rightChildren={
          <Section
            flexDirection="row"
            justifyContent="end"
            gap={2}
            width="fit"
            height="auto"
            wrap
          >
            {isStale ? (
              <Button prominence="secondary" onClick={() => void reload()}>
                {tVersions("stale.reload")}
              </Button>
            ) : (
              <Button
                prominence="secondary"
                icon={SvgHistory}
                disabled={busy}
                onClick={() => void restore(version)}
              >
                {t("restore")}
              </Button>
            )}
            <Button
              prominence="secondary"
              icon={SvgArrowUpRight}
              {...navigation.linkTo(libraryFileHref(file.id))}
            >
              {t("openNewest")}
            </Button>
          </Section>
        }
      />
    </Section>
  );
}
