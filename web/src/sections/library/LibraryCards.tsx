"use client";

import { useState } from "react";
import { useLocale, useTranslations } from "next-intl";
import { SelectCard, Text, type DropdownMenuItem } from "@opal/components";
import { Hoverable } from "@opal/core";
import { Content, Section } from "@opal/layouts";
import { SvgFolder } from "@opal/icons";
import { useNavigation } from "@opal/navigation";
import { timeAgo } from "@opal/time";
import { cn } from "@opal/utils";
import {
  libraryFileHref,
  libraryFileKind,
  libraryFolderHref,
  type LibraryFileKind,
} from "@/lib/library/utils";
import MoreMenu from "@/sections/customize/MoreMenu";
import { FileThumbnail } from "@/sections/file-preview/FileThumbnail";
import type { LibraryItem } from "@/sections/library/LibraryItemActions";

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

interface LibraryCardProps {
  target: LibraryItem;
  menu: DropdownMenuItem[];
}

/** A file's card: a large preview with its name and kind under it. A
 * folder's: a compact card with its icon and name. Each has a "…" menu that
 * shows on hover. */
export function LibraryCard({ target, menu }: LibraryCardProps) {
  const t = useTranslations("library.card");
  const navigation = useNavigation();
  const meta = useLibraryCardMeta();
  const [menuOpen, setMenuOpen] = useState(false);
  const { item } = target;
  const isFile = target.kind === "file";
  return (
    <div
      className="relative min-w-0"
      data-testid={isFile ? "LibraryFileCard" : "LibraryFolderCard"}
    >
      <Hoverable.Root
        group="library-card"
        interaction={menuOpen ? "hover" : "rest"}
      >
        <SelectCard
          role="button"
          aria-label={t("open", { name: item.name })}
          state="empty"
          border={isFile ? "none" : "solid"}
          padding={isFile ? 1.5 : 3}
          rounding={isFile ? 4 : 3}
          onClick={() =>
            navigation.go(
              isFile ? libraryFileHref(item.id) : libraryFolderHref(item.id)
            )
          }
        >
          {target.kind === "file" ? (
            <Section alignItems="stretch" height="auto" gap={2}>
              {/* The file sits on a page that the frame cuts at the bottom */}
              <div className="@container aspect-[16/10] overflow-hidden rounded-12 bg-background-tint-02 px-[9%] pt-[7%]">
                <Section
                  gap={0}
                  className="overflow-hidden rounded-t-08 border border-b-0 border-border-01 bg-background-neutral-01"
                >
                  <FileThumbnail
                    file={{
                      ...target.item,
                      mime_type:
                        target.item.mime_type ?? "application/octet-stream",
                      // Unknown: no text preview, which loads only small files
                      size: target.item.size ?? Number.POSITIVE_INFINITY,
                    }}
                  />
                </Section>
              </div>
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
                  {item.name}
                </Text>
                <Text as="p" font="secondary-body" color="text-03" maxLines={1}>
                  {meta(libraryFileKind(item.name), item.updated_at)}
                </Text>
              </div>
            </Section>
          ) : (
            <div className="min-w-0 pe-8">
              <Content
                icon={SvgFolder}
                title={item.name}
                titleMaxLines={1}
                description={meta("folder", item.updated_at)}
                descriptionMaxLines={1}
              />
            </div>
          )}
        </SelectCard>
        <div
          className={cn(
            "absolute end-2",
            isFile ? "bottom-2.5" : "top-1/2 -translate-y-1/2"
          )}
        >
          <Hoverable.Item group="library-card" variant="appear-on-hover">
            <MoreMenu
              label={t("menu")}
              items={menu}
              width={50}
              onOpenChange={setMenuOpen}
            />
          </Hoverable.Item>
        </div>
      </Hoverable.Root>
    </div>
  );
}
