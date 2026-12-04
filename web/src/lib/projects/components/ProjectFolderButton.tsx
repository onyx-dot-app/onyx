"use client";

import React, {
  createContext,
  useCallback,
  useContext,
  useMemo,
  useState,
} from "react";
import { useTranslations } from "next-intl";
import { useDroppable } from "@dnd-kit/core";
import {
  Button,
  Dropdown,
  SidebarTab,
  useCreateModal,
  type DropdownMenuItem,
} from "@opal/components";
import { ConfirmationModalLayout } from "@opal/layouts";
import { cn } from "@opal/utils";
import { Hoverable } from "@opal/core";
import {
  SvgEdit,
  SvgFolder,
  SvgFolderOpen,
  SvgFolderPartialOpen,
  SvgMoreHorizontal,
  SvgTrash,
} from "@opal/icons";
import ChatButton from "@/sections/sidebar/ChatButton";
import { useAppPosition } from "@/lib/navigation/hooks";
import { noProp } from "@/lib/utils";
import { DRAG_TYPES } from "@/lib/sidebar/constants";
import { useActiveProject } from "@/lib/projects/hooks";
import type { Project } from "@/lib/projects/types";
import { useProjectsContext } from "@/lib/projects/providers";
import ButtonRenaming from "@/refresh-components/buttons/ButtonRenaming";

/**
 * What the folder glyph needs from the row it sits in.
 *
 * It arrives by context rather than as props because `SidebarTab` renders
 * `icon` as a component type and passes it nothing of ours.
 */
interface FolderIconState {
  open: boolean;
  onToggle: () => void;
}
const FolderIconContext = createContext<FolderIconState | null>(null);

/**
 * The folder glyph for a project row: open or closed by fold state, previewing
 * the partial-open folder on hover, and toggling the fold on click without
 * letting the click reach the row underneath.
 *
 * After a click the preview stays off until the pointer leaves, so the icon does
 * not preview the state the user just left.
 *
 * Declared once, at module scope, and that is the point. `SidebarTab` renders
 * `icon` as a component type, so handing it a fresh function each render would
 * be handing it a new type: React tears the button down and builds another,
 * losing keyboard focus the moment you press it and dropping the hover preview
 * on any unrelated re-render. Hover state lives here, where it re-renders
 * without changing type, and the fold state comes through the context.
 */
export function FolderIcon() {
  const t = useTranslations("chat");
  const state = useContext(FolderIconContext);
  const [hovering, setHovering] = useState(false);
  const [previewEnabled, setPreviewEnabled] = useState(true);

  if (!state) return null;
  const { open, onToggle } = state;

  const Glyph =
    hovering && previewEnabled
      ? SvgFolderPartialOpen
      : open
        ? SvgFolderOpen
        : SvgFolder;

  return (
    /* Deliberately not an Opal `Button`. This was a div, promoted to a button
       for its semantics alone — focusable, with a role and keyboard handling.
       It wants none of the chrome Opal's Button brings: focus ring, padding,
       sizing, interaction styling. It is a bare glyph. */
    <button
      type="button"
      data-testid="ProjectFolderIcon"
      // The glyph carries no text, so the control needs its own name and state.
      aria-label={
        open
          ? t("projects.folder.collapse.ariaLabel")
          : t("projects.folder.expand.ariaLabel")
      }
      aria-expanded={open}
      /* Above the tab's click overlay. `SidebarTab` lays an absolute
         `z-99` control over the whole row whenever it has an `onClick`, and a
         statically positioned element can never paint above it — so without
         this the click lands on the row and navigates instead of folding.
         `rightChildren` solves the same problem the same way. */
      className="relative z-100 p-0 cursor-pointer"
      onMouseEnter={() => setHovering(true)}
      onMouseLeave={() => {
        setHovering(false);
        setPreviewEnabled(true);
      }}
      onClick={noProp(() => {
        setPreviewEnabled(false);
        onToggle();
      })}
    >
      <Glyph size={16} className="text-text-03" />
    </button>
  );
}

/**
 * Wrap the row whose `SidebarTab` renders {@link FolderIcon}, so the glyph can
 * read the fold state without the icon component changing identity.
 */
export interface FolderIconProviderProps extends FolderIconState {
  children: React.ReactNode;
}
export function FolderIconProvider({
  open,
  onToggle,
  children,
}: FolderIconProviderProps) {
  const value = useMemo(() => ({ open, onToggle }), [open, onToggle]);
  return (
    <FolderIconContext.Provider value={value}>
      {children}
    </FolderIconContext.Provider>
  );
}

/**
 * A project's sidebar row: the folder tab itself plus, when unfolded, the
 * project's chats. Doubles as a drop target for dragging a chat into it.
 */
// Each project's expansion, kept while its row unmounts: switching the rail's
// window away from Chat and back remounts the rows.
const expandedProjects = new Map<number, boolean>();

export interface ProjectFolderButtonProps {
  project: Project;
}
export function ProjectFolderButton({ project }: ProjectFolderButtonProps) {
  const t = useTranslations("chat");
  const appPosition = useAppPosition();
  const activeProject = useActiveProject();
  const isActiveProject = activeProject?.id === project.id;
  // The project the URL names, else the open chat's.
  const urlProjectId = appPosition.project();
  const isOpenProject =
    urlProjectId !== null ? urlProjectId === project.id : isActiveProject;
  // A remounted row keeps its saved expansion, even when it is the active
  // project. A new row opens when it is the active project, and saves that.
  const [open, setOpenState] = useState(() => {
    const saved = expandedProjects.get(project.id);
    if (saved !== undefined) return saved;
    if (isActiveProject) expandedProjects.set(project.id, true);
    return isActiveProject;
  });
  const setOpen = useCallback(
    (next: boolean | ((prev: boolean) => boolean)) =>
      setOpenState((prev) => {
        const value = typeof next === "function" ? next(prev) : next;
        expandedProjects.set(project.id, value);
        return value;
      }),
    [project.id]
  );
  const deleteConfirmationModal = useCreateModal();
  const { renameProject, deleteProject } = useProjectsContext();
  const [isEditing, setIsEditing] = useState(false);
  const [menuOpen, setMenuOpen] = useState(false);

  // Unfold whichever project the user moves into, so its chats are visible on
  // arrival. Only ever opens: folding it again while still inside the project
  // sticks, because this runs only when the active project changes.
  const [wasActiveProject, setWasActiveProject] = useState(isActiveProject);
  if (wasActiveProject !== isActiveProject) {
    setWasActiveProject(isActiveProject);
    if (isActiveProject) setOpen(true);
  }

  // Make project droppable
  const dropId = `project-${project.id}`;
  const { setNodeRef, isOver } = useDroppable({
    id: dropId,
    data: {
      type: DRAG_TYPES.PROJECT,
      project,
    },
  });

  function handleTextClick() {
    appPosition.openProject(project.id);
  }

  async function handleRename(newName: string) {
    await renameProject(project.id, newName);
  }

  const menuItems: DropdownMenuItem[] = [
    {
      kind: "action",
      id: "rename-project",
      icon: SvgEdit,
      title: t("projects.folder.rename.label"),
      onSelect: () => setIsEditing(true),
    },
    {
      kind: "group",
      items: [
        {
          kind: "action",
          id: "delete-project",
          icon: SvgTrash,
          danger: true,
          title: t("projects.folder.delete.label"),
          onSelect: () => deleteConfirmationModal.toggle(true),
        },
      ],
    },
  ];

  return (
    <div
      ref={setNodeRef}
      className={cn(
        "transition-colors duration-200",
        isOver && "bg-background-tint-03 rounded-08"
      )}
    >
      {/* Confirmation Modal (only for deletion) */}
      <deleteConfirmationModal.Provider>
        <ConfirmationModalLayout
          title={t("projects.folder.deleteModal.title")}
          icon={SvgTrash}
          onClose={() => deleteConfirmationModal.toggle(false)}
          submit={
            <Button
              variant="danger"
              onClick={() => {
                deleteConfirmationModal.toggle(false);
                deleteProject(project.id);
              }}
            >
              {t("projects.folder.deleteModal.confirmButton.label")}
            </Button>
          }
        >
          {t("projects.folder.deleteModal.message")}
        </ConfirmationModalLayout>
      </deleteConfirmationModal.Provider>

      {/* Project Folder */}
      <FolderIconProvider open={open} onToggle={() => setOpen((prev) => !prev)}>
        <Dropdown
          width={60}
          side="right"
          align="end"
          onOpenChange={setMenuOpen}
        >
          {/* The menu flies out beside the whole row, not the button. */}
          <Dropdown.Anchor asChild>
            <Hoverable.Root
              group="ProjectFolderButton"
              interaction={menuOpen ? "hover" : "rest"}
            >
              <SidebarTab
                icon={FolderIcon}
                // Folded, the project's chats are hidden — and a project chat
                // appears nowhere else in the sidebar (Recents excludes them), so
                // the folder itself has to carry the "you are here" mark.
                selected={isOpenProject && (appPosition.isProject() || !open)}
                /* While renaming, drop the click target so the input stays usable. */
                onClick={isEditing ? undefined : noProp(handleTextClick)}
                rightChildren={
                  <>
                    {/* The click stays here: the tab underneath opens the project. */}
                    <div role="presentation" onClick={noProp()}>
                      {/* While renaming the row is an input, so the menu stays
                        away unless its own list is already open. */}
                      {(!isEditing || menuOpen) && (
                        <Hoverable.Item group="ProjectFolderButton">
                          <Dropdown.Trigger asChild>
                            <Button
                              icon={SvgMoreHorizontal}
                              prominence="internal"
                              size="sm"
                              interaction={menuOpen ? "hover" : "rest"}
                              aria-label={t("projects.folder.options.label")}
                            />
                          </Dropdown.Trigger>
                        </Hoverable.Item>
                      )}
                    </div>
                    <Dropdown.Data
                      label={t("projects.folder.options.label")}
                      items={menuItems}
                    />
                  </>
                }
              >
                {isEditing ? (
                  <ButtonRenaming
                    initialName={project.name}
                    onRename={handleRename}
                    onClose={() => setIsEditing(false)}
                  />
                ) : (
                  project.name
                )}
              </SidebarTab>
            </Hoverable.Root>
          </Dropdown.Anchor>
        </Dropdown>
      </FolderIconProvider>

      {/* Project Chat-Sessions */}
      {open &&
        project.chat_sessions.map((chatSession) => (
          <ChatButton
            key={chatSession.id}
            chatSession={chatSession}
            project={project}
            draggable
          />
        ))}
    </div>
  );
}
