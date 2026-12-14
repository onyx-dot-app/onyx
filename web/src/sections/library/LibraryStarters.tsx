"use client";

import { useTranslations } from "next-intl";
import type { LibraryBreadcrumbItem } from "@onyx-ai/shared/api";
import { SelectCard, Text } from "@opal/components";
import { Section } from "@opal/layouts";
import { cn } from "@opal/utils";
import { useNavigation } from "@opal/navigation";
import { SvgUploadCloud } from "@opal/icons";
import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";
import { LIBRARY_STARTERS, STARTER_STYLES } from "@/lib/library/utils";
import { routeWithQuery } from "@/lib/routes";
import { useSettings } from "@/lib/settings/hooks";

interface LibraryStartersProps {
  // The folder shown: a new file goes there. Null at My Library.
  folder: LibraryBreadcrumbItem | null;
  onUpload: () => void;
}

/** "Make something new": a tile for each kind of file, and Upload. Each
 * kind opens a new chat with a starter prompt in the input, not sent, for
 * the user to finish. Without chat sandboxes no chat can make a file, so only
 * Upload shows. */
export function LibraryStarters({ folder, onUpload }: LibraryStartersProps) {
  const t = useTranslations("library.starters");
  const navigation = useNavigation();
  const available = useSettings().chat_sandbox_available ?? false;
  const tiles = [
    ...(available ? LIBRARY_STARTERS : []).map((starter) => {
      const prompt = t(`${starter}.prompt`);
      return {
        key: starter,
        ...STARTER_STYLES[starter],
        onClick: () =>
          navigation.go(
            routeWithQuery("/app", {
              [SEARCH_PARAM_NAMES.USER_PROMPT]: folder
                ? t("inFolder", { name: folder.name, id: folder.id, prompt })
                : prompt,
            })
          ),
      };
    }),
    {
      key: "upload" as const,
      icon: SvgUploadCloud,
      fill: "bg-background-neutral-02",
      stroke: "stroke-text-03",
      onClick: onUpload,
    },
  ];
  return (
    <Section gap={2} alignItems="stretch" height="auto">
      <Text as="h2" font="secondary-body" color="text-03">
        {t("title")}
      </Text>
      {/* Narrow pages scroll the tiles sideways, not the page */}
      <div className="-mx-1 overflow-x-auto px-1 pb-1">
        <Section
          flexDirection="row"
          justifyContent="start"
          alignItems="stretch"
          height="auto"
          gap={3}
        >
          {tiles.map(({ key, icon: Icon, fill, stroke, onClick }) => (
            <div key={key} className="min-w-[8rem] flex-1">
              <SelectCard
                role="button"
                aria-label={t(`${key}.label`)}
                data-testid={`LibraryStarter/${key}`}
                state="empty"
                border="none"
                padding={1}
                rounding={4}
                onClick={onClick}
              >
                <Section gap={1.5} alignItems="stretch" height="auto">
                  <Section
                    height="auto"
                    className={cn("aspect-[16/10] rounded-12", fill)}
                  >
                    <Icon
                      size={32}
                      className={cn("size-8 [&_*]:stroke-[1.5]", stroke)}
                    />
                  </Section>
                  <div className="px-1">
                    <Text as="p" font="main-ui-body" color="text-04">
                      {t(`${key}.label`)}
                    </Text>
                  </div>
                </Section>
              </SelectCard>
            </div>
          ))}
        </Section>
      </div>
    </Section>
  );
}
