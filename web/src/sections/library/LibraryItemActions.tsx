"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import { useTranslations } from "next-intl";
import {
  Button,
  InputTypeIn,
  Modal,
  SelectCard,
  Text,
  type DropdownMenuItem,
} from "@opal/components";
import {
  ConfirmationModalLayout,
  Content,
  InputVertical,
  Section,
  toast,
} from "@opal/layouts";
import { LineLoader } from "@opal/loaders";
import {
  SvgArrowExchange,
  SvgDownload,
  SvgEdit,
  SvgExternalLink,
  SvgFolder,
  SvgFolderPlus,
  SvgHistory,
  SvgRevert,
  SvgTrash,
} from "@opal/icons";
import { useNavigation } from "@opal/navigation";
import { buildImgUrl } from "@/app/app/components/files/images/utils";
import { downloadFile } from "@/lib/download";
import {
  revalidateLibrary,
  useLibraryFolder,
  useLibraryRoot,
} from "@/lib/library/hooks";
import { libraryFileHref, libraryFolderHref } from "@/lib/library/paths";
import {
  createFolder,
  deleteForever,
  moveToTrash,
  restoreFromTrash,
  updateFile,
  updateFolder,
} from "@/lib/library/svc";
import type {
  LibraryFile,
  LibraryFolder,
  LibraryItemRef,
} from "@/lib/library/types";
import { LibraryBreadcrumb } from "@/sections/library/LibraryBreadcrumb";

/** A file or folder that a menu acts on. */
export type LibraryItem =
  | { kind: "file"; item: LibraryFile }
  | { kind: "folder"; item: LibraryFolder };

type Dialog =
  | { kind: "rename"; target: LibraryItem }
  | { kind: "move"; target: LibraryItem }
  | { kind: "newFolder"; parentId: string }
  | { kind: "deleteForever"; target: LibraryItem };

function ref(target: LibraryItem): LibraryItemRef {
  return { kind: target.kind, id: target.item.id };
}

function parentOf(target: LibraryItem): string | null {
  return target.kind === "file" ? target.item.folder_id : target.item.parent_id;
}

/**
 * The commands on Library items, and the dialogs they open. A page renders
 * `dialogs` once and builds each card's menu from `fileMenu`, `folderMenu`
 * or `trashMenu`.
 */
export function useLibraryItemActions({
  onTrashed,
}: {
  // After a move to trash, as a file page that must leave the file
  onTrashed?: () => void;
} = {}) {
  const t = useTranslations("library");
  const navigation = useNavigation();
  const [dialog, setDialog] = useState<Dialog | null>(null);
  const close = () => setDialog(null);

  /** Runs `work` with a toast for its outcome; true when it succeeded. */
  async function run<T>(
    work: () => Promise<T>,
    success: string | ((result: T) => string)
  ): Promise<boolean> {
    try {
      const result = await work();
      toast.success(typeof success === "string" ? success : success(result));
      return true;
    } catch (error) {
      toast.error(errorText(error));
      return false;
    } finally {
      await revalidateLibrary();
    }
  }

  function errorText(error: unknown): string {
    return t("toasts.error", {
      detail: error instanceof Error ? error.message : "",
    });
  }

  /** Restore from the Trash; the toast names the item as it came back, with
   * " (n)" when a live item took its name. */
  function restore(target: LibraryItem) {
    return run(
      () => restoreFromTrash([ref(target)]),
      ({ items }) =>
        t("toasts.restored", { name: items[0]?.name ?? target.item.name })
    );
  }

  function trash(target: LibraryItem) {
    const name = target.item.name;
    void (async () => {
      try {
        await moveToTrash([ref(target)]);
        onTrashed?.();
        const id = toast.success(t("toasts.trashed", { name }), {
          action: {
            icon: SvgRevert,
            label: t("actions.restore"),
            onClick: () => {
              toast.dismiss(id);
              void restore(target);
            },
          },
        });
      } catch (error) {
        toast.error(errorText(error));
      } finally {
        await revalidateLibrary();
      }
    })();
  }

  function fileMenu(file: LibraryFile): DropdownMenuItem[] {
    const target: LibraryItem = { kind: "file", item: file };
    return [
      {
        kind: "action",
        id: "open",
        title: t("actions.open"),
        icon: SvgExternalLink,
        onSelect: () => navigation.go(libraryFileHref(file.id)),
      },
      {
        kind: "action",
        id: "rename",
        title: t("actions.rename"),
        icon: SvgEdit,
        onSelect: () => setDialog({ kind: "rename", target }),
      },
      {
        kind: "action",
        id: "move",
        title: t("actions.move"),
        icon: SvgArrowExchange,
        onSelect: () => setDialog({ kind: "move", target }),
      },
      {
        kind: "action",
        id: "download",
        title: t("actions.download"),
        icon: SvgDownload,
        onSelect: () =>
          downloadFile(file.name, { url: buildImgUrl(file.file_id) }),
      },
      {
        kind: "action",
        id: "versions",
        title: t("actions.versions"),
        icon: SvgHistory,
        onSelect: () =>
          navigation.go(`${libraryFileHref(file.id)}?tab=versions`),
      },
      {
        kind: "action",
        id: "trash",
        title: t("actions.trash"),
        icon: SvgTrash,
        danger: true,
        onSelect: () => trash(target),
      },
    ];
  }

  function folderMenu(folder: LibraryFolder): DropdownMenuItem[] {
    const target: LibraryItem = { kind: "folder", item: folder };
    return [
      {
        kind: "action",
        id: "open",
        title: t("actions.open"),
        icon: SvgExternalLink,
        onSelect: () => navigation.go(libraryFolderHref(folder.id)),
      },
      {
        kind: "action",
        id: "rename",
        title: t("actions.rename"),
        icon: SvgEdit,
        onSelect: () => setDialog({ kind: "rename", target }),
      },
      {
        kind: "action",
        id: "move",
        title: t("actions.move"),
        icon: SvgArrowExchange,
        onSelect: () => setDialog({ kind: "move", target }),
      },
      {
        kind: "action",
        id: "trash",
        title: t("actions.trash"),
        icon: SvgTrash,
        danger: true,
        onSelect: () => trash(target),
      },
    ];
  }

  function trashMenu(target: LibraryItem): DropdownMenuItem[] {
    return [
      {
        kind: "action",
        id: "restore",
        title: t("actions.restore"),
        icon: SvgRevert,
        onSelect: () => void restore(target),
      },
      {
        kind: "action",
        id: "deleteForever",
        title: t("actions.deleteForever"),
        icon: SvgTrash,
        danger: true,
        onSelect: () => setDialog({ kind: "deleteForever", target }),
      },
    ];
  }

  const dialogs =
    dialog === null ? null : dialog.kind === "rename" ? (
      <NameModal
        title={t("modals.rename.title")}
        submitLabel={t("modals.rename.submit")}
        initialName={dialog.target.item.name}
        onClose={close}
        onSubmit={async (name) => {
          if (dialog.target.kind === "file")
            await updateFile(dialog.target.item.id, { name });
          else await updateFolder(dialog.target.item.id, { name });
          toast.success(t("toasts.renamed", { name }));
          await revalidateLibrary();
        }}
      />
    ) : dialog.kind === "newFolder" ? (
      <NameModal
        title={t("modals.newFolder.title")}
        submitLabel={t("modals.newFolder.submit")}
        initialName=""
        placeholder={t("modals.newFolder.placeholder")}
        onClose={close}
        onSubmit={async (name) => {
          await createFolder(dialog.parentId, name);
          toast.success(t("toasts.folderCreated", { name }));
          await revalidateLibrary();
        }}
      />
    ) : dialog.kind === "move" ? (
      <MoveModal
        target={dialog.target}
        onClose={close}
        onMove={(folder) =>
          run(
            async () => {
              if (dialog.target.kind === "file")
                await updateFile(dialog.target.item.id, {
                  folder_id: folder.id,
                });
              else
                await updateFolder(dialog.target.item.id, {
                  parent_id: folder.id,
                });
            },
            t("toasts.moved", {
              name: dialog.target.item.name,
              folder: folder.name,
            })
          )
        }
      />
    ) : (
      <ConfirmationModalLayout
        icon={SvgTrash}
        color="error"
        title={t("modals.deleteForever.title")}
        onClose={close}
        submit={
          <Button
            variant="danger"
            onClick={() => {
              const target = dialog.target;
              close();
              void run(
                () => deleteForever([ref(target)]),
                t("toasts.deleted", { name: target.item.name })
              );
            }}
          >
            {t("modals.deleteForever.submit")}
          </Button>
        }
      >
        {t("modals.deleteForever.description", {
          name: dialog.target.item.name,
        })}
      </ConfirmationModalLayout>
    );

  return {
    fileMenu,
    folderMenu,
    trashMenu,
    restore,
    newFolder: (parentId: string) => setDialog({ kind: "newFolder", parentId }),
    dialogs,
  };
}

interface NameModalProps {
  title: string;
  submitLabel: string;
  initialName: string;
  placeholder?: string;
  onClose: () => void;
  // Throws to keep the dialog open with the error
  onSubmit: (name: string) => Promise<void>;
}

/** Rename and New folder: one name field. A failed save keeps the dialog
 * open with the typed name and the error under it. */
function NameModal({
  title,
  submitLabel,
  initialName,
  placeholder,
  onClose,
  onSubmit,
}: NameModalProps) {
  const t = useTranslations("library.modals");
  const [name, setName] = useState(initialName);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  // The dialog opens on the name; Radix would focus the close button first.
  useEffect(() => {
    inputRef.current?.focus();
  }, []);
  const trimmed = name.trim();
  const changed = trimmed !== "" && trimmed !== initialName;

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!changed || saving) return;
    setSaving(true);
    try {
      await onSubmit(trimmed);
      onClose();
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : String(failure));
      setSaving(false);
    }
  }

  return (
    <Modal open onOpenChange={(open) => !open && onClose()}>
      <Modal.Content width="sm">
        <Modal.Header
          icon={initialName ? SvgEdit : SvgFolderPlus}
          title={title}
          onClose={onClose}
        />
        <form onSubmit={submit}>
          <Modal.Body>
            <InputVertical
              title={t("name.label")}
              withLabel="library-name"
              error={error ?? undefined}
            >
              <InputTypeIn
                id="library-name"
                ref={inputRef}
                value={name}
                placeholder={placeholder}
                onChange={(event) => {
                  setName(event.target.value);
                  setError(null);
                }}
                onFocus={(event) => {
                  // Select the name without its extension, as a file
                  // manager does.
                  const dot = event.target.value.lastIndexOf(".");
                  event.target.setSelectionRange(
                    0,
                    dot > 0 ? dot : event.target.value.length
                  );
                }}
              />
            </InputVertical>
          </Modal.Body>
          <Modal.Footer>
            <Button prominence="secondary" type="button" onClick={onClose}>
              {t("cancel")}
            </Button>
            <Button type="submit" disabled={!changed || saving}>
              {submitLabel}
            </Button>
          </Modal.Footer>
        </form>
      </Modal.Content>
    </Modal>
  );
}

interface MoveModalProps {
  target: LibraryItem;
  onClose: () => void;
  // False keeps the dialog open
  onMove: (folder: LibraryFolder) => Promise<boolean>;
}

/** Move: walk the folders from My Library and move the item into one. */
function MoveModal({ target, onClose, onMove }: MoveModalProps) {
  const t = useTranslations("library.modals");
  const tLibrary = useTranslations("library");
  const root = useLibraryRoot();
  const [openId, setOpenId] = useState<string | null>(null);
  const shownId = openId ?? parentOf(target) ?? root.data?.folder.id ?? null;
  const { data, error, moreFolders, loadingMore, loadMore } = useLibraryFolder(
    shownId,
    "name"
  );
  const [moving, setMoving] = useState(false);
  // A folder cannot move into itself, so it is not listed.
  const folders = (data?.folders ?? []).filter(
    (folder) => !(target.kind === "folder" && folder.id === target.item.id)
  );
  const here = data?.folder;

  return (
    <Modal open onOpenChange={(open) => !open && onClose()}>
      <Modal.Content width="sm" height="lg">
        <Modal.Header
          icon={SvgArrowExchange}
          title={t("move.title", { name: target.item.name })}
          description={t("move.description")}
          onClose={onClose}
        >
          {data && (
            <LibraryBreadcrumb
              trail={data.breadcrumb.slice(0, -1)}
              current={data.folder}
              onOpen={setOpenId}
            />
          )}
        </Modal.Header>
        <Modal.Body padding={2}>
          {error ? (
            <Text as="p" color="status-error-05">
              {error.message}
            </Text>
          ) : !data ? (
            <LineLoader />
          ) : folders.length === 0 ? (
            <Section padding={4} height="auto">
              <Text as="p" font="secondary-body" color="text-03">
                {t("move.empty")}
              </Text>
            </Section>
          ) : (
            <Section gap={0.5} alignItems="stretch" height="auto">
              {folders.map((folder) => (
                <SelectCard
                  key={folder.id}
                  role="button"
                  aria-label={t("move.openFolder", { name: folder.name })}
                  state="empty"
                  border="none"
                  padding={2}
                  rounding={2}
                  onClick={() => setOpenId(folder.id)}
                >
                  <Content
                    icon={SvgFolder}
                    title={folder.name}
                    titleMaxLines={1}
                  />
                </SelectCard>
              ))}
              {moreFolders && (
                <Button
                  prominence="tertiary"
                  disabled={loadingMore}
                  onClick={loadMore}
                >
                  {tLibrary("loadMore")}
                </Button>
              )}
            </Section>
          )}
        </Modal.Body>
        <Modal.Footer>
          <Button prominence="secondary" onClick={onClose}>
            {t("cancel")}
          </Button>
          <Button
            disabled={!here || here.id === parentOf(target) || moving}
            onClick={async () => {
              if (!here) return;
              setMoving(true);
              if (await onMove(here)) onClose();
              else setMoving(false);
            }}
          >
            {t("move.submit")}
          </Button>
        </Modal.Footer>
      </Modal.Content>
    </Modal>
  );
}
