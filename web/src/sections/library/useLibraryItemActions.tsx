"use client";

import { useCallback, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import {
  Button,
  useCreateModal,
  type DropdownMenuItem,
} from "@opal/components";
import { ConfirmationModalLayout, toast } from "@opal/layouts";
import {
  SvgArrowUpRight,
  SvgDownload,
  SvgEdit,
  SvgFolderOpen,
  SvgHistory,
  SvgSearch,
  SvgSparkle,
  SvgTrash,
} from "@opal/icons";
import { useNavigation } from "@opal/navigation";
import { buildImgUrl } from "@/app/app/components/files/images/utils";
import { downloadFile } from "@/lib/download";
import { errorHandlingFetcher, fetchErrorDetail } from "@/lib/fetcher";
import { askOnyxLink } from "@/lib/library/askOnyx";
import { SWR_KEYS } from "@/lib/swr-keys";
import {
  deleteLibraryItems,
  patchItem,
  revalidateLibrary,
} from "@/lib/library/api";
import { libraryFileVersionsHref } from "@/lib/library/paths";
import { useAppPosition } from "@/lib/navigation/hooks";
import { closeFileTab, updateLibraryTabs } from "@/lib/library/tabs";
import type {
  LibraryChild,
  LibraryFileView,
  LibraryItemRef,
} from "@/lib/library/types";
import { RenameModal } from "@/sections/library/LibraryNameModal";
import MoveDialog from "@/sections/library/MoveDialog";

type NamedTarget = LibraryItemRef & { name: string };

function toRef(row: LibraryItemRef): LibraryItemRef {
  return { kind: row.kind, id: row.id };
}

function fileIds(ref: LibraryItemRef): string[] {
  return ref.kind === "file" ? [ref.id] : [];
}

interface UseLibraryItemActionsOptions {
  /** Called with an item that the user deleted. */
  onRemoved?: (ref: LibraryItemRef) => void;
  /** Adds Open, first in the row menu. */
  onOpen?: (row: LibraryChild) => void;
  /**
   * The row's folder, for Move. Undefined while it is not known yet, which
   * leaves Move out. Keep it stable.
   */
  moveSourceOf: (row: LibraryChild) => string | undefined;
  /** The viewer's My files root, for the Move dialog. */
  myRootId?: string | null;
}

/** The row actions of a Library list, and their dialogs. */
export function useLibraryItemActions({
  onRemoved,
  onOpen,
  moveSourceOf,
  myRootId = null,
}: UseLibraryItemActionsOptions) {
  const t = useTranslations("library.actions");
  const navigation = useNavigation();
  const appPosition = useAppPosition();
  const tFile = useTranslations("library.file");
  const renameModal = useCreateModal();
  const deleteModal = useCreateModal();
  const [deleteTarget, setDeleteTarget] = useState<NamedTarget | null>(null);
  const [renameTarget, setRenameTarget] = useState<NamedTarget | null>(null);
  const moveModal = useCreateModal();
  const [moving, setMoving] = useState<{
    row: LibraryChild;
    source: string;
  } | null>(null);
  const [pending, setPending] = useState(false);
  // Actions run one at a time, in order: a delete or Searchable change made
  // while another runs waits for it instead of being dropped.
  const queueRef = useRef<Promise<unknown>>(Promise.resolve());
  const queuedRef = useRef(0);

  const { mutate } = useSWRConfig();
  const readFile = useCallback(
    (fileId: string): Promise<LibraryFileView | undefined> => {
      const key = SWR_KEYS.libraryFile(fileId);
      return mutate<LibraryFileView>(
        key,
        async (cached) => cached ?? errorHandlingFetcher<LibraryFileView>(key),
        { revalidate: false }
      );
    },
    [mutate]
  );

  const serial = useCallback((run: () => Promise<void>): Promise<void> => {
    queuedRef.current += 1;
    setPending(true);
    const next = queueRef.current.then(run).finally(() => {
      queuedRef.current -= 1;
      if (queuedRef.current === 0) setPending(false);
    });
    queueRef.current = next.catch(() => undefined);
    return next;
  }, []);

  const confirmDelete = useCallback(
    (ref: LibraryItemRef): Promise<void> =>
      serial(async () => {
        let goneFileIds: string[];
        try {
          goneFileIds = await deleteLibraryItems([ref]);
        } catch (caught) {
          await revalidateLibrary(fileIds(ref));
          toast.error(fetchErrorDetail(caught) ?? t("deleteError"));
          return;
        }
        updateLibraryTabs((state) =>
          goneFileIds.reduce(
            (next, id) => closeFileTab(next, id, null).state,
            state
          )
        );
        onRemoved?.(ref);
        await revalidateLibrary([], { goneFileIds });
        toast.success(t("deleted", { count: 1 }));
      }),
    [t, serial, onRemoved]
  );

  const setSearchable = useCallback(
    (ref: LibraryItemRef, searchable: boolean): Promise<void> =>
      serial(async () => {
        try {
          await patchItem(ref, { searchable });
        } catch (caught) {
          toast.error(fetchErrorDetail(caught) ?? t("searchableError"));
        }
        // A folder's setting also applies to each file under it.
        await revalidateLibrary(fileIds(ref), {
          allFiles: ref.kind === "folder",
        });
      }),
    [t, serial]
  );

  // Ask Onyx goes back to the file's chat, or starts one with the file
  // (`askOnyxLink`). A list row does not carry the file's chat, so the pick
  // reads the file first, from the cache when a page read it.
  const askOnyx = useCallback(
    (row: LibraryChild): void => {
      const fallback = {
        id: row.id,
        origin_chat_id: null,
        origin_chat_owned: false,
      };
      void readFile(row.id)
        .catch(() => undefined)
        .then((file) =>
          navigation.go(askOnyxLink(appPosition, file ?? fallback).href)
        );
    },
    [appPosition, navigation, readFile]
  );

  // Stable, so the table keeps its cells and an open row menu on a re-render.
  const rowActions = useCallback(
    (row: LibraryChild): DropdownMenuItem[] => {
      const storedFileId = row.file_id;
      const open: DropdownMenuItem[] = onOpen
        ? [
            {
              kind: "action",
              id: "open",
              title: t("open"),
              icon: SvgArrowUpRight,
              onSelect: () => onOpen(row),
            },
          ]
        : [];
      const askOnyxItem: DropdownMenuItem[] =
        row.kind === "file"
          ? [
              {
                kind: "action",
                id: "ask-onyx",
                title: tFile("askOnyx"),
                icon: SvgSparkle,
                onSelect: () => askOnyx(row),
              },
            ]
          : [];
      const fileItems: DropdownMenuItem[] =
        row.kind === "file" && storedFileId
          ? [
              {
                kind: "action",
                id: "download",
                title: t("download"),
                icon: SvgDownload,
                onSelect: () =>
                  downloadFile(row.name, {
                    url: buildImgUrl(storedFileId),
                  }),
              },
              {
                kind: "action",
                id: "version-history",
                title: t("versionHistory"),
                icon: SvgHistory,
                onSelect: () => navigation.go(libraryFileVersionsHref(row.id)),
              },
            ]
          : [];
      const source = moveSourceOf(row);
      const moveItem: DropdownMenuItem[] =
        source === undefined
          ? []
          : [
              {
                kind: "action",
                id: "move",
                title: t("move"),
                icon: SvgFolderOpen,
                onSelect: () => {
                  setMoving({ row, source });
                  moveModal.toggle(true);
                },
              },
            ];
      return [
        ...open,
        ...askOnyxItem,
        {
          kind: "action",
          id: "rename",
          title: t("rename"),
          icon: SvgEdit,
          onSelect: () => {
            setRenameTarget({ kind: row.kind, id: row.id, name: row.name });
            renameModal.toggle(true);
          },
        },
        ...moveItem,
        ...fileItems,
        {
          kind: "toggle",
          id: "searchable",
          title: t("searchable"),
          // A folder above that is not searchable turns the row off: its own
          // switch would change nothing, so it names that folder instead.
          description: row.searchable_off_by_folder
            ? t("searchableOffByFolder", {
                folder: row.searchable_off_by_folder.name,
              })
            : t("searchableDescription"),
          disabled: row.searchable_off_by_folder != null,
          icon: SvgSearch,
          checked: row.searchable && row.searchable_off_by_folder == null,
          onCheckedChange: (checked) => void setSearchable(toRef(row), checked),
        },
        {
          kind: "group",
          items: [
            {
              kind: "action",
              id: "delete",
              title: t("delete"),
              icon: SvgTrash,
              danger: true,
              onSelect: () => {
                setDeleteTarget({ kind: row.kind, id: row.id, name: row.name });
                deleteModal.toggle(true);
              },
            },
          ],
        },
      ];
    },
    [
      t,
      tFile,
      askOnyx,
      onOpen,
      moveSourceOf,
      navigation,
      renameModal.toggle,
      moveModal.toggle,
      deleteModal.toggle,
      setSearchable,
    ]
  );

  const modals = (
    <>
      {renameTarget && (
        <renameModal.Provider>
          <RenameModal
            key={`${renameTarget.kind}:${renameTarget.id}:${renameTarget.name}`}
            item={renameTarget}
          />
        </renameModal.Provider>
      )}
      {deleteTarget && (
        <deleteModal.Provider>
          <ConfirmationModalLayout
            icon={SvgTrash}
            title={t("deleteOneTitle", { name: deleteTarget.name })}
            submit={
              <Button
                variant="danger"
                disabled={pending}
                onClick={() => {
                  deleteModal.toggle(false);
                  void confirmDelete(toRef(deleteTarget));
                }}
              >
                {t("delete")}
              </Button>
            }
          >
            {deleteTarget.kind === "folder"
              ? t("deleteFolderDescription")
              : t("deleteFileDescription")}
          </ConfirmationModalLayout>
        </deleteModal.Provider>
      )}
      {moving && (
        <moveModal.Provider>
          <MoveDialog
            key={`${moving.row.kind}:${moving.row.id}`}
            item={moving.row}
            sourceFolderId={moving.source}
            myRootId={myRootId}
          />
        </moveModal.Provider>
      )}
    </>
  );

  return {
    rowActions,
    /** Ask Onyx about a file row, for a button on the row. Stable. */
    askOnyx,
    /** Render once beside the list. */
    modals,
  };
}
