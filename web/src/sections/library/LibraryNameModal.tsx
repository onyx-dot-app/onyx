"use client";

import { useCallback, useEffect, useRef, useState, type Ref } from "react";
import { useTranslations } from "next-intl";
import {
  BasicModalFooter,
  Button,
  InputTypeIn,
  Modal,
  useModal,
} from "@opal/components";
import { InputPadder, InputVertical } from "@opal/layouts";
import { SvgEdit, SvgFolderPlus } from "@opal/icons";
import { useFocusOnMount } from "@opal/hooks";
import type { IconFunctionComponent } from "@opal/types";
import { fetchErrorDetail } from "@/lib/fetcher";
import { createFolder, patchItem, revalidateLibrary } from "@/lib/library/api";
import type { LibraryItemRef } from "@/lib/library/types";

interface LibraryNameModalProps {
  field: string;
  icon: IconFunctionComponent;
  title: string;
  label: string;
  placeholder?: string;
  initial: string;
  inputRef: Ref<HTMLInputElement>;
  cancelLabel: string;
  submitLabel: string;
  errorLabel: string;
  /** Saves the trimmed name; a throw shows its detail under the input. */
  onSubmit: (name: string) => Promise<void>;
}

/** A dialog with one name input. Render it in a `useCreateModal` Provider. */
function LibraryNameModal({
  field,
  icon,
  title,
  label,
  placeholder,
  initial,
  inputRef,
  cancelLabel,
  submitLabel,
  errorLabel,
  onSubmit,
}: LibraryNameModalProps) {
  const modal = useModal();
  const [name, setName] = useState(initial);
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const trimmed = name.trim();
  // False once this dialog is gone: the owner's `toggle` then belongs to the
  // dialog that opened after it.
  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  async function submit() {
    if (!trimmed || submitting) return;
    setSubmitting(true);
    setError(null);
    try {
      await onSubmit(trimmed);
      if (mounted.current) modal.toggle(false);
    } catch (caught) {
      setError(fetchErrorDetail(caught) ?? errorLabel);
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <Modal open={modal.isOpen} onOpenChange={modal.toggle}>
      <Modal.Content width="sm">
        <Modal.Header
          icon={icon}
          title={title}
          onClose={() => modal.toggle(false)}
        />
        <Modal.Body padding={2}>
          <InputPadder>
            <InputVertical
              withLabel={field}
              title={label}
              error={error ?? undefined}
            >
              <InputTypeIn
                id={field}
                ref={inputRef}
                placeholder={placeholder}
                value={name}
                variant={submitting ? "disabled" : error ? "error" : "primary"}
                onChange={(event) => {
                  setName(event.target.value);
                  setError(null);
                }}
                onKeyDown={(event) => {
                  if (event.key !== "Enter" || event.nativeEvent.isComposing)
                    return;
                  event.preventDefault();
                  void submit();
                }}
              />
            </InputVertical>
          </InputPadder>
        </Modal.Body>
        <Modal.Footer>
          <BasicModalFooter
            cancel={
              <Button
                prominence="secondary"
                onClick={() => modal.toggle(false)}
              >
                {cancelLabel}
              </Button>
            }
            submit={
              <Button disabled={!trimmed || submitting} onClick={submit}>
                {submitLabel}
              </Button>
            }
          />
        </Modal.Footer>
      </Modal.Content>
    </Modal>
  );
}

interface RenameModalProps {
  item: LibraryItemRef & { name: string };
}

/** The length of a file name before its extension, as the backend splits it:
 * 0 for ".env", whose extension is "env". */
function stemLength(item: RenameModalProps["item"]): number {
  if (item.kind === "folder") return item.name.length;
  const dot = item.name.lastIndexOf(".");
  return dot < 0 ? item.name.length : dot;
}

/** Renames a Library file or folder. */
export function RenameModal({ item }: RenameModalProps) {
  const t = useTranslations("library.rename");

  // Selects the name without its extension, which a file must keep.
  const selectStemOnMount = useCallback(
    (element: HTMLInputElement | null) => {
      if (!element) return;
      element.focus();
      element.setSelectionRange(0, stemLength(item));
    },
    [item]
  );

  return (
    <LibraryNameModal
      field="library-rename-name"
      icon={SvgEdit}
      title={t("title", { name: item.name })}
      label={t("name")}
      initial={item.name}
      inputRef={selectStemOnMount}
      cancelLabel={t("cancel")}
      submitLabel={t("save")}
      errorLabel={t("error")}
      onSubmit={async (name) => {
        if (name === item.name) return;
        await patchItem(item, { name });
        await revalidateLibrary(item.kind === "file" ? [item.id] : [], {
          allFiles: item.kind === "folder",
        });
      }}
    />
  );
}

/** Names and creates a folder in `parentId`. */
export function NewFolderModal({ parentId }: { parentId: string }) {
  const t = useTranslations("library.newFolder");
  const focusOnMount = useFocusOnMount<HTMLInputElement>();
  return (
    <LibraryNameModal
      field="library-new-folder-name"
      icon={SvgFolderPlus}
      title={t("title")}
      label={t("name.title")}
      placeholder={t("name.placeholder")}
      initial=""
      inputRef={focusOnMount}
      cancelLabel={t("cancel")}
      submitLabel={t("create")}
      errorLabel={t("error")}
      onSubmit={async (name) => {
        await createFolder(parentId, name);
        await revalidateLibrary();
      }}
    />
  );
}
