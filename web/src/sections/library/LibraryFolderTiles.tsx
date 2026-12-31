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
              <Section
                flexDirection="row"
                gap={0}
                height="auto"
                padding={[0, 2, 0, 0]}
              >
                {/* The link holds the name, so the name keeps its tooltip,
                    and a new tab and a drag work as on any link. */}
                <NavLink
                  href={libraryFolderHref(folder.id)}
                  aria-label={t("open", { name: folder.name })}
                  className="flex min-w-0 flex-1 items-center gap-2 rounded-12 py-3 ps-3 pe-2 outline-none focus-visible:ring-2 focus-visible:ring-border-04"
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
                </NavLink>
                <div className="shrink-0">
                  <Hoverable.Item group={HOVER_GROUP} variant="appear-on-hover">
                    <LibraryRowMenu row={folder} items={menu.itemsOf(folder)} />
                  </Hoverable.Item>
                </div>
              </Section>
            </SelectCard>
          </Hoverable.Root>
        ))}
      </CardGrid>
    </LibraryRowMenuProvider>
  );
}
