"use client";

import { useFormatter, useTranslations } from "next-intl";
import { Button, Tabs } from "@opal/components";
import { KeyValue, Section } from "@opal/layouts";
import { SvgFolderOpen, SvgX } from "@opal/icons";
import { useNavigation } from "@opal/navigation";
import { cn } from "@opal/utils";
import { useFormatBytes } from "@/hooks/useFormatBytes";
import type {
  LibraryDrawerTab,
  LibraryVersionRestore,
} from "@/lib/library/hooks";
import { libraryFolderHref } from "@/lib/library/paths";
import type { LibraryFileView } from "@/lib/library/types";
import { useAppPosition } from "@/lib/navigation/hooks";
import LibraryVersionsPanel from "@/sections/library/LibraryVersionsPanel";
import type { ShownVersion } from "@/sections/library/types";
import { SidePanel } from "@/sections/side-panel/SidePanel";

// The drawer's width in rem, beside the document.
const DRAWER_WIDTH = 22;

interface LibraryFileDetailsProps {
  file: LibraryFileView;
  /** undefined while it loads; null when the version is not there. */
  shown: ShownVersion | null | undefined;
  location: string;
}

/**
 * The Details tab: location, modified, size, searchable, origin chat.
 * Modified, size and version are the shown version's, else the newest's.
 */
function LibraryFileDetails({
  file,
  shown,
  location,
}: LibraryFileDetailsProps) {
  const t = useTranslations("library.file.details");
  const tMissing = useTranslations("library.file.versionNotFound");
  const format = useFormatter();
  const formatBytes = useFormatBytes();
  const appPosition = useAppPosition();
  const navigation = useNavigation();

  return (
    <Section
      data-testid="library-file-details"
      gap={4}
      alignItems="stretch"
      justifyContent="start"
      height="auto"
    >
      <KeyValue label={t("location")} value={location} />
      <Section alignItems="start" height="auto">
        <Button
          prominence="secondary"
          icon={SvgFolderOpen}
          {...navigation.linkTo(libraryFolderHref(file.folder_id))}
        >
          {t("openFolder")}
        </Button>
      </Section>
      {shown === null ? (
        // The preview says "Version not found"; do not show the newest's data.
        <KeyValue label={t("version")} value={tMissing("title")} />
      ) : (
        <>
          <KeyValue
            label={t("modified")}
            value={format.dateTime(
              new Date(shown?.modifiedAt ?? file.updated_at),
              { dateStyle: "medium", timeStyle: "short" }
            )}
          />
          <KeyValue
            label={t("size")}
            value={formatBytes(shown?.size ?? file.size)}
          />
          <KeyValue
            label={t("version")}
            value={t("versionValue", {
              version: shown?.version ?? file.newest_version,
            })}
          />
        </>
      )}
      <KeyValue
        label={t("searchable")}
        value={
          // A folder that is off wins over the file's own flag.
          file.searchable_off_by_folder
            ? t("noByFolder", { folder: file.searchable_off_by_folder.name })
            : file.searchable
              ? t("yes")
              : t("no")
        }
      />
      {file.origin_chat_id && (
        <Section alignItems="start" height="auto">
          <Button
            prominence="secondary"
            {...appPosition.linkToChat(file.origin_chat_id)}
          >
            {t("openChat")}
          </Button>
        </Section>
      )}
    </Section>
  );
}

interface LibraryFileDrawerProps extends LibraryFileDetailsProps {
  /** The open tab, or null when the drawer is closed. */
  tab: LibraryDrawerTab | null;
  onTabChange: (tab: LibraryDrawerTab) => void;
  onClose: () => void;
  /** The `?version` in the URL, or null for the newest version. */
  requestedVersion: number | null;
  /** The page's restore, shared with its other restore controls. */
  restore: LibraryVersionRestore;
  fullScreen: boolean;
}

/**
 * Details and Versions, beside the document; full screen on a phone. Escape
 * closes it, and focus goes back to the control that opened it.
 */
export default function LibraryFileDrawer({
  tab,
  onTabChange,
  onClose,
  requestedVersion,
  restore,
  fullScreen,
  ...details
}: LibraryFileDrawerProps) {
  const t = useTranslations("library.file");
  return (
    // Full screen, the drawer is fixed over the page and takes no width.
    <SidePanel
      open={tab !== null}
      onEscape={onClose}
      width={fullScreen ? 0 : DRAWER_WIDTH}
      className="shrink-0"
    >
      {tab !== null && (
        <Section
          data-testid="library-file-panel"
          width={fullScreen ? "full" : DRAWER_WIDTH}
          shrink={false}
          justifyContent="start"
          alignItems="stretch"
          gap={0}
          className={cn(
            "bg-background-neutral-00 overflow-y-auto",
            fullScreen ? "fixed inset-0 z-50" : "border-s border-border-01"
          )}
        >
          <Tabs
            value={tab}
            onValueChange={(value) =>
              onTabChange(value === "versions" ? "versions" : "details")
            }
            variant="underline"
          >
            <Section
              flexDirection="row"
              justifyContent="between"
              gap={2}
              height="auto"
              padding={2}
            >
              <Tabs.List>
                <Tabs.Trigger value="details">{t("tabs.details")}</Tabs.Trigger>
                <Tabs.Trigger value="versions">
                  {t("tabs.versions")}
                </Tabs.Trigger>
              </Tabs.List>
              <Button
                prominence="tertiary"
                size="md"
                icon={SvgX}
                tooltip={t("drawer.close")}
                aria-label={t("drawer.close")}
                onClick={onClose}
              />
            </Section>
            <div className="overflow-y-auto px-4 pb-20">
              <Tabs.Content value="details">
                <LibraryFileDetails {...details} />
              </Tabs.Content>
              <Tabs.Content value="versions">
                <LibraryVersionsPanel
                  file={details.file}
                  requestedVersion={requestedVersion}
                  restore={restore}
                />
              </Tabs.Content>
            </div>
          </Tabs>
        </Section>
      )}
    </SidePanel>
  );
}
