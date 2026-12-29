"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import {
  BasicModalFooter,
  Button,
  Modal,
  Table,
  Tag,
  Text,
  useModal,
  type TableColumn,
} from "@opal/components";
import { ErrorState, Section, toast } from "@opal/layouts";
import {
  SvgArrowUpRight,
  SvgChevronRight,
  SvgFolder,
  SvgFolderOpen,
  SvgRevert,
} from "@opal/icons";
import { useNavigation } from "@opal/navigation";
import { NoItems } from "@/lib/common/components";
import { fetchErrorDetail } from "@/lib/fetcher";
import { moveItems, revalidateLibrary } from "@/lib/library/api";
import { LIBRARY_PAGE_SIZE } from "@/lib/library/constants";
import { useLibraryChildren, useLibraryFolder } from "@/lib/library/hooks";
import { useLibraryCrumbs } from "@/lib/library/labelHooks";
import {
  folderTrail,
  LIBRARY_MY_FILES_PATH,
  libraryFolderHref,
} from "@/lib/library/paths";
import type { LibraryChild, LibraryItemRef } from "@/lib/library/types";
import Breadcrumb from "@/refresh-components/Breadcrumb";
import { useCloseDialog } from "@/sections/library/useCloseDialog";

interface MoveDialogProps {
  /** The item to move. It is in `sourceFolderId`. */
  item: LibraryChild;
  sourceFolderId: string;
  /** The viewer's My files root, shown as "My files". */
  myRootId: string | null;
}

/**
 * Browses folders and moves `item` into the picked folder, or the open one.
 * A moved folder and its subtree cannot be picked or opened. Render it in a
 * `useCreateModal` Provider.
 */
export default function MoveDialog({
  item,
  sourceFolderId,
  myRootId,
}: MoveDialogProps) {
  const t = useTranslations("library.move");
  const { labelOf, crumbsOf } = useLibraryCrumbs(myRootId);
  const modal = useModal();
  const closeDialog = useCloseDialog();
  const navigation = useNavigation();
  const [browseId, setBrowseId] = useState(sourceFolderId);
  const [page, setPage] = useState(0);
  const [pickedId, setPickedId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const folderQuery = useLibraryFolder(browseId);
  const folder = folderQuery.data;
  const children = useLibraryChildren(browseId, {
    page,
    pageSize: LIBRARY_PAGE_SIZE,
    sort: "name",
    order: "asc",
    kind: "folder",
  });
  const rowsStale = children.error !== undefined;
  const folders = rowsStale ? [] : (children.data?.items ?? []);
  const totalFolders = rowsStale ? 0 : (children.data?.total_items ?? 0);

  const movedFolderId = item.kind === "folder" ? item.id : null;
  const canOpen = (row: LibraryChild) => row.id !== movedFolderId;
  const canPick = (row: LibraryChild) =>
    canOpen(row) && row.id !== sourceFolderId;
  const pickBlockedReason = (row: LibraryChild) =>
    !canOpen(row)
      ? t("movingFolder")
      : row.id === sourceFolderId
        ? t("alreadyHere")
        : null;

  const crumbs = folder ? crumbsOf(folderTrail(folder)) : [];

  const picked = folders.find((row) => row.id === pickedId && canPick(row));
  const targetId = picked?.id ?? folder?.id ?? null;
  const targetName = picked
    ? picked.name
    : folder
      ? labelOf(folder.id, folder.name)
      : "";
  const insideMoved =
    folder?.breadcrumb.some((crumb) => crumb.id === movedFolderId) ?? false;
  const canMove =
    targetId !== null &&
    targetId !== sourceFolderId &&
    !insideMoved &&
    !submitting;
  // Why "Move here" is off in the open folder. In the folder that holds the
  // items nothing is wrong yet, so the hint says what to do.
  const blockedHint =
    picked || !folder
      ? null
      : folder.id === sourceFolderId
        ? t("pickHint")
        : null;

  function browse(id: string) {
    setBrowseId(id);
    setPage(0);
    setPickedId(null);
    setError(null);
  }

  // A moved folder moves every file under it, so each cached file rereads.
  function revalidateMoved(ref: LibraryItemRef) {
    return ref.kind === "file"
      ? revalidateLibrary([ref.id], { allFiles: false })
      : revalidateLibrary([], { allFiles: true });
  }

  async function submit() {
    if (!canMove || targetId === null) return;
    setSubmitting(true);
    setError(null);
    const ref: LibraryItemRef = { kind: item.kind, id: item.id };
    const targetHref =
      targetId === myRootId
        ? LIBRARY_MY_FILES_PATH
        : libraryFolderHref(targetId);
    try {
      await moveItems([ref], targetId);
      await revalidateMoved(ref);
      closeDialog();
      const toastId = toast.success(
        t("moved", { count: 1, folder: targetName }),
        {
          action: {
            icon: SvgArrowUpRight,
            label: t("openFolder"),
            onClick: () => {
              toast.dismiss(toastId);
              navigation.go(targetHref);
            },
          },
          actions: [
            {
              icon: SvgRevert,
              label: t("undo"),
              showLabel: true,
              onClick: () => {
                toast.dismiss(toastId);
                void moveBack(ref);
              },
            },
          ],
        }
      );
    } catch (caught) {
      setError(fetchErrorDetail(caught) ?? t("error"));
    } finally {
      setSubmitting(false);
    }
  }

  async function moveBack(ref: LibraryItemRef) {
    try {
      await moveItems([ref], sourceFolderId);
      await revalidateMoved(ref);
      toast.success(t("movedBack", { count: 1 }));
    } catch (caught) {
      toast.error(fetchErrorDetail(caught) ?? t("undoError"));
    }
  }

  const columns: TableColumn<LibraryChild>[] = [
    {
      kind: "qualifier",
      content: "icon",
      icon: () => SvgFolder,
      selectLabel: (row) => t("pick", { name: row.name }),
      selectDisabledReason: pickBlockedReason,
    },
    {
      kind: "data",
      field: "name",
      title: t("columns.name"),
      weight: 100,
      truncate: true,
      hideable: false,
      // The folders always come in name order.
      sortable: false,
      cell: (name, row) => (
        <Section
          flexDirection="row"
          justifyContent="start"
          gap={0.5}
          height="auto"
        >
          <Text
            font="main-ui-body"
            color={canOpen(row) ? "text-04" : "text-02"}
            maxLines={1}
            overflowTooltip
          >
            {name}
          </Text>
          {row.id === sourceFolderId && <Tag title={t("currentFolder")} />}
        </Section>
      ),
    },
    {
      kind: "actions",
      showColumnVisibility: false,
      // The folder list has no sort; the column only opens a folder.
      showSorting: false,
      cell: (row) =>
        canOpen(row) ? (
          <Button
            size="sm"
            prominence="tertiary"
            icon={SvgChevronRight}
            aria-label={t("open", { name: row.name })}
            tooltip={t("open", { name: row.name })}
            onClick={() => browse(row.id)}
          />
        ) : null,
    },
  ];

  const title = t("titleOne", { name: item.name });

  return (
    <Modal open={modal.isOpen} onOpenChange={modal.toggle}>
      <Modal.Content width="md" data-testid="library-move-dialog">
        <Modal.Header
          icon={SvgFolderOpen}
          title={title}
          onClose={() => modal.toggle(false)}
        />
        <Modal.Body padding={1}>
          <Section gap={0.5} alignItems="stretch" height="auto">
            {crumbs.length > 0 && (
              <Section
                data-testid="library-move-breadcrumb"
                alignItems="start"
                height="auto"
              >
                <Breadcrumb
                  items={crumbs}
                  onNavigate={(index) => {
                    const crumb = crumbs[index];
                    if (crumb) browse(String(crumb.id));
                  }}
                />
              </Section>
            )}
            {folderQuery.error ? (
              <ErrorState title={t("loadError")} />
            ) : (
              <Table
                key={browseId}
                label={t("tableLabel")}
                items={folders}
                columns={columns}
                getRowId={(row) => row.id}
                pageSize={LIBRARY_PAGE_SIZE}
                footer={
                  page > 0 || totalFolders > LIBRARY_PAGE_SIZE ? {} : undefined
                }
                selectionBehavior={
                  folders.length > 0 ? "single-select" : "no-select"
                }
                values={new Set(picked ? [picked.id] : [])}
                onSelectionChange={(next) => {
                  const [first] = Array.from(next);
                  setPickedId(first ?? null);
                  setError(null);
                }}
                serverSide={{
                  totalItems: totalFolders,
                  isLoading: children.isLoading || folderQuery.isLoading,
                  onPaginationChange: (pageIndex) => {
                    setPage(pageIndex);
                    setPickedId(null);
                  },
                  onSortingChange: () => undefined,
                  onQueryChange: () => undefined,
                }}
                emptyState={
                  children.error ? (
                    <ErrorState title={t("loadError")} />
                  ) : (
                    <Section height="auto" padding={2}>
                      <NoItems title={t("empty")} fillPage={false} />
                    </Section>
                  )
                }
              />
            )}
            {blockedHint && (
              <Text as="p" font="secondary-body" color="text-03">
                {blockedHint}
              </Text>
            )}
            {error && (
              <Text as="p" font="secondary-body" color="status-error-05">
                {error}
              </Text>
            )}
          </Section>
        </Modal.Body>
        <Modal.Footer>
          <BasicModalFooter
            cancel={
              <Button
                prominence="secondary"
                onClick={() => modal.toggle(false)}
              >
                {t("cancel")}
              </Button>
            }
            submit={
              <Button disabled={!canMove} onClick={submit}>
                {picked ? t("moveInto", { name: picked.name }) : t("moveHere")}
              </Button>
            }
          />
        </Modal.Footer>
      </Modal.Content>
    </Modal>
  );
}
