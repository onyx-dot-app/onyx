"use client";

import { useTranslations } from "next-intl";
import { SidebarTab } from "@opal/components";
import { SidebarLayouts, useSidebarFolded } from "@opal/layouts";
import { useNavigation } from "@opal/navigation";
import {
  SvgFolder,
  SvgFolderOpen,
  SvgHome,
  SvgMoreHorizontal,
} from "@opal/icons";
import type { IconFunctionComponent } from "@opal/types";
import {
  useCurrentLibraryView,
  useCurrentTopFolderId,
  useLibraryDrives,
  useLibrarySubfolders,
} from "@/lib/library/hooks";
import {
  LIBRARY_MY_FILES_PATH,
  LIBRARY_VIEWS,
  libraryFolderHref,
  type LibraryView,
} from "@/lib/library/paths";

const VIEW_ICONS = {
  all: SvgHome,
  myFiles: SvgFolder,
} satisfies Record<LibraryView, IconFunctionComponent>;

/**
 * The Library window: Home, My files and the folders at the top of My files.
 * The folder that holds the open folder or file is selected.
 */
export default function LibrarySidebarContent() {
  const t = useTranslations("library.sidebar");
  const navigation = useNavigation();
  const currentView = useCurrentLibraryView();
  const drives = useLibraryDrives();
  const { folders, complete, isLoading } = useLibrarySubfolders(
    drives.root?.id ?? null
  );
  const topFolderId = useCurrentTopFolderId(
    drives.isLoading || isLoading ? undefined : folders
  );
  // Folded, the folders would be a column of the same icon.
  const folded = useSidebarFolded();
  const isSelected = (view: LibraryView) =>
    currentView === view &&
    // Nothing is selected until the page's folder is known, so the selection
    // does not jump from My files to the folder.
    (view === "all" || topFolderId === null);

  return (
    <SidebarLayouts.Body scrollKey="library-sidebar">
      <SidebarLayouts.Section>
        {LIBRARY_VIEWS.map(({ view, href }) => (
          <SidebarTab
            key={view}
            icon={VIEW_ICONS[view]}
            {...navigation.linkTo(href, { scroll: false })}
            selected={isSelected(view)}
          >
            {t(view)}
          </SidebarTab>
        ))}
        {!folded && folders.length > 0 && (
          <div className="ps-5" data-testid="library-sidebar-folders">
            {folders.map((folder) => {
              const selected = folder.id === topFolderId;
              return (
                <SidebarTab
                  key={folder.id}
                  icon={selected ? SvgFolderOpen : SvgFolder}
                  {...navigation.linkTo(libraryFolderHref(folder.id), {
                    scroll: false,
                  })}
                  selected={selected}
                >
                  {folder.name}
                </SidebarTab>
              );
            })}
            {!complete && (
              <SidebarTab
                icon={SvgMoreHorizontal}
                variant="sidebar-light"
                {...navigation.linkTo(LIBRARY_MY_FILES_PATH, { scroll: false })}
              >
                {t("allFolders")}
              </SidebarTab>
            )}
          </div>
        )}
      </SidebarLayouts.Section>
    </SidebarLayouts.Body>
  );
}
