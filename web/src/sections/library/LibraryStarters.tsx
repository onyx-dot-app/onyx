"use client";

import { useTranslations } from "next-intl";
import { SelectCard, Text } from "@opal/components";
import { Section } from "@opal/layouts";
import { cn } from "@opal/utils";
import { useNavigation } from "@opal/navigation";
import {
  LIBRARY_STARTERS,
  STARTER_STYLES,
  newChatWithPromptHref,
} from "@/lib/library/starters";
import type { LibraryCrumb } from "@/lib/library/types";
import { useSettings } from "@/lib/settings/hooks";

interface LibraryStartersProps {
  // The folder shown: a new file goes there. Null at My Library.
  folder: LibraryCrumb | null;
}

/** "Make something new": a tile for each kind of file. Each opens a new
 * chat with a starter prompt in the input, not sent, for the user to finish.
 * Without chat sandboxes no chat can make a file, so it shows nothing. */
export function LibraryStarters({ folder }: LibraryStartersProps) {
  const t = useTranslations("library.starters");
  const navigation = useNavigation();
  const available = useSettings().chat_sandbox_available ?? false;
  if (!available) return null;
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
          {LIBRARY_STARTERS.map((starter) => {
            const { icon: Icon, fill, stroke } = STARTER_STYLES[starter];
            const prompt = t(`${starter}.prompt`);
            return (
              <div key={starter} className="min-w-[8rem] flex-1">
                <SelectCard
                  role="button"
                  aria-label={t(`${starter}.label`)}
                  data-testid={`LibraryStarter/${starter}`}
                  state="empty"
                  border="none"
                  padding={1}
                  rounding={4}
                  onClick={() =>
                    navigation.go(
                      newChatWithPromptHref(
                        folder
                          ? t("inFolder", {
                              name: folder.name,
                              id: folder.id,
                              prompt,
                            })
                          : prompt
                      )
                    )
                  }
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
                        {t(`${starter}.label`)}
                      </Text>
                    </div>
                  </Section>
                </SelectCard>
              </div>
            );
          })}
        </Section>
      </div>
    </Section>
  );
}
