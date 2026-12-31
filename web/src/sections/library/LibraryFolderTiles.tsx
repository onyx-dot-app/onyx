"use client";

import { useTranslations } from "next-intl";
import { SelectCard, Text, type DropdownMenuItem } from "@opal/components";
import { Hoverable } from "@opal/core";
import { CardGrid, Section } from "@opal/layouts";
import { SvgFolder } from "@opal/icons";
import { NavLink } from "@opal/navigation";
import { libraryFolderHref } from "@/lib/library/paths";
import type { LibraryChild } from "@/lib/library/types";
import {
  LibraryRowMenu,
  LibraryRowMenuProvider,
  useLibraryRowMenu,
} from "@/sections/library/LibraryRowMenu";

const HOVER_GROUP = "library-folder-tile";

interface LibraryFolderTilesProps {
  folders: LibraryChild[];
  rowActions: (row: LibraryChild) => DropdownMenuItem[];
}

/** The folders of an open folder as tiles, each with its row menu. */
export default function LibraryFolderTiles({
  folders,
  rowActions,
}: LibraryFolderTilesProps) {
  const t = useTranslations("library.table");
  const menu = useLibraryRowMenu(rowActions);
  return (
    <LibraryRowMenuProvider value={menu.state}>
      <CardGrid columns="one-to-three" gap={3}>
        {folders.map((folder) => (
          <Hoverable.Root
            key={folder.id}
            group={HOVER_GROUP}
            data-testid="library-folder-tile"
            onContextMenu={(event) => menu.openAt(folder, event)}
          >
            <SelectCard state="empty" border="solid" padding={0} rounding={3}>
              <div className="relative">
                {/* Over the whole tile, so a new tab and a drag work as on
                    any link; the menu lies above it. */}
                <NavLink
                  href={libraryFolderHref(folder.id)}
                  aria-label={t("open", { name: folder.name })}
                  className="absolute inset-0 z-10 rounded-12 outline-none focus-visible:ring-2 focus-visible:ring-border-04"
                />
                <Section
                  flexDirection="row"
                  justifyContent="start"
                  gap={2}
                  height="auto"
                  padding={[2, 2, 2, 3]}
                >
                  <SvgFolder size={16} className="shrink-0 stroke-text-03" />
                  <div className="min-w-0 flex-1">
                    <Text
                      as="p"
                      font="main-ui-action"
                      color="text-04"
                      maxLines={1}
                      overflowTooltip
                    >
                      {folder.name}
                    </Text>
                  </div>
                  <div className="relative z-20 shrink-0">
                    <Hoverable.Item
                      group={HOVER_GROUP}
                      variant="appear-on-hover"
                    >
                      <LibraryRowMenu
                        row={folder}
                        items={menu.itemsOf(folder)}
                      />
                    </Hoverable.Item>
                  </div>
                </Section>
              </div>
            </SelectCard>
          </Hoverable.Root>
        ))}
      </CardGrid>
    </LibraryRowMenuProvider>
  );
}
