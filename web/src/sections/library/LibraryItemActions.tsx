"use client";

import { useRef, useState, type FormEvent } from "react";
import { useTranslations } from "next-intl";
import type {
  LibraryFileSnapshot,
  LibraryFolderSnapshot,
} from "@onyx-ai/shared/api";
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
  SvgTrash,
} from "@opal/icons";
import type { IconFunctionComponent } from "@opal/types";
import { useNavigation } from "@opal/navigation";
import { buildImgUrl } from "@/app/app/components/files/images/utils";
import { downloadFile } from "@/lib/download";
import {
  revalidateLibrary,
  useLibraryFolder,
  useLibraryRoot,
  useLibraryRun,
} from "@/lib/library/hooks";
import { libraryFileHref, libraryFolderHref } from "@/lib/library/utils";
import { SWR_KEYS } from "@/lib/swr-keys";
import { createFolder, deleteItems, updateItem } from "@/lib/library/svc";
import { LibraryBreadcrumb } from "@/sections/library/LibraryBreadcrumb";

/** A file or folder that a menu acts on. */
export type LibraryItem =
  | { kind: "file"; item: LibraryFileSnapshot }
  | { kind: "folder"; item: LibraryFolderSnapshot };

type Dialog =
  | { kind: "rename" | "move" | "delete"; target: LibraryItem }
  | { kind: "newFolder"; parentId: string };

function parentOf(target: LibraryItem): string | null {
  return target.kind === "file" ? target.item.folder_id : target.item.parent_id;
}

/**
 * The commands on Library items, and the dialogs they open. A page renders
 * `dialogs` once and builds each card's menu with `menu`.
 */
export function useLibraryItemActions(onDeleted?: () => void) {
  const t = useTranslations("library");
  const navigation = useNavigation();
  const run = useLibraryRun();
  const [dialog, setDialog] = useState<Dialog | null>(null);
  const close = () => setDialog(null);

  function menu(target: LibraryItem): DropdownMenuItem[] {
    const { id, name } = target.item;
    const action = (
      key: "open" | "rename" | "move" | "download" | "delete",
      icon: IconFunctionComponent,
      onSelect: () => void
    ): DropdownMenuItem => ({
      kind: "action",
      id: key,
      title: t(`actions.${key}`),
      icon,
      danger: key === "delete",
      onSelect,
    });
    return [
      action("open", SvgExternalLink, () =>
        navigation.go(
          target.kind === "file" ? libraryFileHref(id) : libraryFolderHref(id)
        )
      ),
      action("rename", SvgEdit, () => setDialog({ kind: "rename", target })),
      action("move", SvgArrowExchange, () =>
        setDialog({ kind: "move", target })
      ),
      ...(target.kind === "file"
        ? [
            action("download", SvgDownload, () =>
              downloadFile(name, { url: buildImgUrl(target.item.file_id) })
            ),
          ]
        : []),
      action("delete", SvgTrash, () => setDialog({ kind: "delete", target })),
    ];
  }

  let dialogs = null;
  if (dialog?.kind === "newFolder")
    dialogs = (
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
    );
  else if (dialog) {
    const { kind, target } = dialog;
    const ref = { kind: target.kind, id: target.item.id };
    dialogs =
      kind === "rename" ? (
        <NameModal
          title={t("modals.rename.title")}
          submitLabel={t("modals.rename.submit")}
          initialName={target.item.name}
          onClose={close}
          onSubmit={async (name) => {
            await updateItem(ref, { name });
            toast.success(t("toasts.renamed", { name }));
            await revalidateLibrary();
          }}
        />
      ) : kind === "move" ? (
        <MoveModal
          target={target}
          onClose={close}
          onMove={(folder) =>
            run(
              () =>
                updateItem(
                  ref,
                  target.kind === "file"
                    ? { folder_id: folder.id }
                    : { parent_id: folder.id }
                ),
              t("toasts.moved", { name: target.item.name, folder: folder.name })
            )
          }
        />
      ) : (
        <ConfirmationModalLayout
          icon={SvgTrash}
          color="error"
          title={t("modals.delete.title", { name: target.item.name })}
          onClose={close}
          submit={
            <Button
              variant="danger"
              onClick={async () => {
                close();
                const deleted = await run(
                  () => deleteItems([ref]),
                  t("toasts.deleted", { name: target.item.name }),
                  target.kind === "file"
                    ? SWR_KEYS.libraryFile(target.item.id)
                    : undefined
                );
                if (deleted) onDeleted?.();
              }}
            >
              {t("modals.delete.submit")}
            </Button>
          }
        >
          {t(`modals.delete.${target.kind}`)}
        </ConfirmationModalLayout>
      );
  }

  return {
    menu,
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
      <Modal.Content
        width="sm"
        // The dialog opens on the name, not on its close button
        onOpenAutoFocus={(event) => {
          event.preventDefault();
          inputRef.current?.focus();
        }}
      >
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
  onMove: (folder: LibraryFolderSnapshot) => Promise<boolean>;
}

/** Move: walk the folders from My Library and move the item into one. */
function MoveModal({ target, onClose, onMove }: MoveModalProps) {
  const t = useTranslations("library");
  const root = useLibraryRoot();
  const [openId, setOpenId] = useState<string | null>(null);
  const { data, error, moreFolders, loadingMore, loadMore } = useLibraryFolder(
    openId ?? parentOf(target) ?? root.data?.folder.id ?? null,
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
          title={t("modals.move.title", { name: target.item.name })}
          description={t("modals.move.description")}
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
                {t("modals.move.empty")}
              </Text>
            </Section>
          ) : (
            <Section gap={0.5} alignItems="stretch" height="auto">
              {folders.map((folder) => (
                <SelectCard
                  key={folder.id}
                  role="button"
                  aria-label={t("modals.move.openFolder", {
                    name: folder.name,
                  })}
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
                  {t("loadMore")}
                </Button>
              )}
            </Section>
          )}
        </Modal.Body>
        <Modal.Footer>
          <Button prominence="secondary" onClick={onClose}>
            {t("modals.cancel")}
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
            {t("modals.move.submit")}
          </Button>
        </Modal.Footer>
      </Modal.Content>
    </Modal>
  );
}
