"use client";

import { useTranslations } from "next-intl";
import { SelectCard, Text } from "@opal/components";
import { Section } from "@opal/layouts";
import { cn } from "@opal/utils";
import { useNavigation } from "@opal/navigation";
import { SvgUploadCloud } from "@opal/icons";
import type { IconFunctionComponent } from "@opal/types";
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
  // Opens the file picker of the page's upload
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
  const starters = available ? LIBRARY_STARTERS : [];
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
          {starters.map((starter) => {
            const prompt = t(`${starter}.prompt`);
            return (
              <StarterTile
                key={starter}
                {...STARTER_STYLES[starter]}
                label={t(`${starter}.label`)}
                testId={`LibraryStarter/${starter}`}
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
              />
            );
          })}
          <StarterTile
            icon={SvgUploadCloud}
            fill="bg-background-neutral-02"
            stroke="stroke-text-03"
            label={t("upload.label")}
            testId="LibraryStarter/upload"
            onClick={onUpload}
          />
        </Section>
      </div>
    </Section>
  );
}

interface StarterTileProps {
  icon: IconFunctionComponent;
  fill: string;
  stroke: string;
  label: string;
  testId: string;
  onClick: () => void;
}

function StarterTile({
  icon: Icon,
  fill,
  stroke,
  label,
  testId,
  onClick,
}: StarterTileProps) {
  return (
    <div className="min-w-[8rem] flex-1">
      <SelectCard
        role="button"
        aria-label={label}
        data-testid={testId}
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
              {label}
            </Text>
          </div>
        </Section>
      </SelectCard>
    </div>
  );
}
