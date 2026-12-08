"use client";

import { useState, type ReactNode } from "react";
import { useLocale, useTranslations } from "next-intl";
import {
  Button,
  Dropdown,
  SelectCard,
  Text,
  type DropdownMenuItem,
} from "@opal/components";
import { Hoverable } from "@opal/core";
import { Content, Section } from "@opal/layouts";
import { SvgFolder, SvgMoreHorizontal } from "@opal/icons";
import { timeAgo } from "@opal/time";
import type { LibraryFileKind } from "@/lib/library/fileKind";
import type { LibraryFile, LibraryFolder } from "@/lib/library/types";
import { FileThumbnail } from "@/sections/file-preview/FileThumbnail";

/** "3 hours ago", or "just now" in the first minute. */
export function useLibraryTimeAgo() {
  const t = useTranslations("library");
  const locale = useLocale();
  // The compact form has no unit under a minute
  return (time: string) =>
    timeAgo(time, locale, true) === null
      ? t("card.justNow")
      : (timeAgo(time, locale) ?? t("card.justNow"));
}

/** "Doc · 3 hours ago": what a card says under its name. */
export function useLibraryCardMeta() {
  const t = useTranslations("library");
  const ago = useLibraryTimeAgo();
  return (kind: LibraryFileKind | "folder", time: string) =>
    t("card.meta", { kind: t(`kinds.${kind}`), time: ago(time) });
}

interface CardMenuProps {
  items: DropdownMenuItem[];
  onOpenChange: (open: boolean) => void;
}

function CardMenu({ items, onOpenChange }: CardMenuProps) {
  const t = useTranslations("library.card");
  return (
    <Dropdown align="end" width={50} onOpenChange={onOpenChange}>
      <Dropdown.Trigger asChild>
        <Button
          size="sm"
          prominence="tertiary"
          icon={SvgMoreHorizontal}
          aria-label={t("menu")}
          tooltip={t("menu")}
        />
      </Dropdown.Trigger>
      <Dropdown.Data label={t("menu")} items={items} />
    </Dropdown>
  );
}

interface LibraryCardFrameProps {
  label: string;
  onOpen?: () => void;
  menu: DropdownMenuItem[];
  preview: ReactNode;
  title: string;
  meta: string;
  testId: string;
}

/** A Library card: a large preview, the name and a line under it, and a
 * "…" menu that shows on hover. */
function LibraryCardFrame({
  label,
  onOpen,
  menu,
  preview,
  title,
  meta,
  testId,
}: LibraryCardFrameProps) {
  const [menuOpen, setMenuOpen] = useState(false);
  return (
    <div className="relative min-w-0" data-testid={testId}>
      <Hoverable.Root
        group="library-card"
        interaction={menuOpen ? "hover" : "rest"}
      >
        <SelectCard
          role={onOpen ? "button" : "group"}
          aria-label={label}
          state="empty"
          border="none"
          padding={1.5}
          rounding={4}
          onClick={onOpen}
        >
          <Section alignItems="stretch" height="auto" gap={2}>
            {preview}
            <div className="min-w-0 ps-1 pe-9 pb-1">
              {/* Names come from the model or the user */}
              <Text
                as="p"
                dir="auto"
                font="main-ui-action"
                color="text-05"
                maxLines={1}
                overflowTooltip
              >
                {title}
              </Text>
              <Text as="p" font="secondary-body" color="text-03" maxLines={1}>
                {meta}
              </Text>
            </div>
          </Section>
        </SelectCard>
        <div className="absolute end-2 bottom-2.5">
          <Hoverable.Item group="library-card" variant="appear-on-hover">
            <CardMenu items={menu} onOpenChange={setMenuOpen} />
          </Hoverable.Item>
        </div>
      </Hoverable.Root>
    </div>
  );
}

interface LibraryFileCardProps {
  file: LibraryFile;
  // The time under the name: when it changed, or when it went to trash
  meta: string;
  onOpen?: () => void;
  menu: DropdownMenuItem[];
}

export function LibraryFileCard({
  file,
  meta,
  onOpen,
  menu,
}: LibraryFileCardProps) {
  const t = useTranslations("library.card");
  return (
    <LibraryCardFrame
      testId="LibraryFileCard"
      label={t("open", { name: file.name })}
      onOpen={onOpen}
      menu={menu}
      title={file.name}
      meta={meta}
      preview={
        // The file sits on a page that the frame cuts at the bottom
        <div className="@container aspect-[16/10] overflow-hidden rounded-12 bg-background-tint-02 px-[9%] pt-[7%]">
          <Section
            gap={0}
            className="overflow-hidden rounded-t-08 border border-b-0 border-border-01 bg-background-neutral-01"
          >
            <FileThumbnail
              file={{
                ...file,
                mime_type: file.mime_type ?? "application/octet-stream",
                // Unknown: no text preview, which loads only small files
                size: file.size ?? Number.POSITIVE_INFINITY,
              }}
            />
          </Section>
        </div>
      }
    />
  );
}

interface LibraryFolderCardProps {
  folder: LibraryFolder;
  // The line under the name; when it changed by default
  meta?: string;
  onOpen?: () => void;
  menu: DropdownMenuItem[];
}

/** A folder: a compact card with its icon, name and item count. */
export function LibraryFolderCard({
  folder,
  meta,
  onOpen,
  menu,
}: LibraryFolderCardProps) {
  const t = useTranslations("library.card");
  const cardMeta = useLibraryCardMeta();
  const [menuOpen, setMenuOpen] = useState(false);
  return (
    <div className="relative min-w-0" data-testid="LibraryFolderCard">
      <Hoverable.Root
        group="library-folder"
        interaction={menuOpen ? "hover" : "rest"}
      >
        <SelectCard
          role={onOpen ? "button" : "group"}
          aria-label={t("open", { name: folder.name })}
          state="empty"
          border="solid"
          padding={3}
          rounding={3}
          onClick={onOpen}
        >
          <div className="min-w-0 pe-8">
            <Content
              icon={SvgFolder}
              title={folder.name}
              titleMaxLines={1}
              description={meta ?? cardMeta("folder", folder.updated_at)}
              descriptionMaxLines={1}
            />
          </div>
        </SelectCard>
        <div className="absolute end-2 top-1/2 -translate-y-1/2">
          <Hoverable.Item group="library-folder" variant="appear-on-hover">
            <CardMenu items={menu} onOpenChange={setMenuOpen} />
          </Hoverable.Item>
        </div>
      </Hoverable.Root>
    </div>
  );
}
