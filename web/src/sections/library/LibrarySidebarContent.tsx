"use client";

import { useState } from "react";
import useSWR from "swr";
import { useTranslations } from "next-intl";
import { SidebarTab } from "@opal/components";
import { SvgLibrary } from "@opal/icons";
import { SidebarLayouts } from "@opal/layouts";
import { useNavigation, usePathname } from "@opal/navigation";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { useLibraryRoot } from "@/lib/library/hooks";
import { LIBRARY_PATH, libraryFolderHref } from "@/lib/library/paths";
import type { LibraryFolderContents } from "@/lib/library/types";
import {
  LIBRARY_FILE_VIEWS,
  LIBRARY_VIEWS,
  libraryViewHref,
} from "@/lib/library/views";
import { SWR_KEYS } from "@/lib/swr-keys";
import {
  FolderIcon,
  FolderIconProvider,
} from "@/lib/projects/components/ProjectFolderButton";

const FOLDER_PATH = `${LIBRARY_PATH}/folders/`;

/** A folder's first page by name; the tree shows its folders. */
function useFolderPage(folderId: string | null) {
  return useSWR<LibraryFolderContents, Error>(
    folderId ? SWR_KEYS.libraryFolder(folderId, "name", null) : null,
    errorHandlingFetcher
  );
}

interface FolderTreeProps {
  parentId: string;
  currentId: string | null;
  // The folders from the root to the open folder: they start open
  openPath: Set<string>;
}

function FolderTree({ parentId, currentId, openPath }: FolderTreeProps) {
  const { data } = useFolderPage(parentId);
  return data?.folders.map((folder) => (
    <FolderRow
      key={folder.id}
      id={folder.id}
      name={folder.name}
      currentId={currentId}
      openPath={openPath}
    />
  ));
}

interface FolderRowProps extends Omit<FolderTreeProps, "parentId"> {
  id: string;
  name: string;
}

function FolderRow({ id, name, currentId, openPath }: FolderRowProps) {
  const navigation = useNavigation();
  const [toggled, setToggled] = useState<boolean | null>(null);
  const open = toggled ?? openPath.has(id);
  return (
    <>
      <FolderIconProvider open={open} onToggle={() => setToggled(!open)}>
        <SidebarTab
          icon={FolderIcon}
          {...navigation.linkTo(libraryFolderHref(id), { scroll: false })}
          selected={currentId === id}
        >
          {name}
        </SidebarTab>
      </FolderIconProvider>
      {open && (
        <div className="ps-4">
          <FolderTree parentId={id} currentId={currentId} openPath={openPath} />
        </div>
      )}
    </>
  );
}

/** The Library window: My Library with its folder tree, then the views of
 * the whole Library's files. */
export default function LibrarySidebarContent() {
  const t = useTranslations("library");
  const navigation = useNavigation();
  const pathname = usePathname();
  const root = useLibraryRoot();
  const currentId = pathname.startsWith(FOLDER_PATH)
    ? pathname.slice(FOLDER_PATH.length).split("/")[0] || null
    : null;
  const current = useFolderPage(currentId);
  const openPath = new Set(
    current.data?.breadcrumb.map((crumb) => crumb.id) ?? []
  );
  const rootId = root.data?.folder.id;
  return (
    <SidebarLayouts.Body scrollKey="library-sidebar">
      <SidebarLayouts.Section>
        <SidebarTab
          icon={SvgLibrary}
          {...navigation.linkTo(LIBRARY_PATH, { scroll: false })}
          selected={pathname === LIBRARY_PATH}
        >
          {t("breadcrumb.root")}
        </SidebarTab>
        {rootId && (
          <div className="ps-4">
            <FolderTree
              parentId={rootId}
              currentId={currentId}
              openPath={openPath}
            />
          </div>
        )}
      </SidebarLayouts.Section>
      <SidebarLayouts.Section title={t("views.title")}>
        {LIBRARY_FILE_VIEWS.map((view) => {
          const href = libraryViewHref(view);
          return (
            <SidebarTab
              key={view}
              icon={LIBRARY_VIEWS[view].icon}
              {...navigation.linkTo(href, { scroll: false })}
              selected={pathname === href}
            >
              {t(`views.${view}`)}
            </SidebarTab>
          );
        })}
      </SidebarLayouts.Section>
    </SidebarLayouts.Body>
  );
}
