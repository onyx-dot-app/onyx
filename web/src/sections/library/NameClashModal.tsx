"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { Button, InputCheckbox, Modal, Text } from "@opal/components";
import { InputHorizontal, Section } from "@opal/layouts";
import { SvgFiles } from "@opal/icons";
import { useLibraryViewer } from "@/lib/library/hooks";
import { useLibraryVersionAuthor } from "@/lib/library/labelHooks";
import type { LibraryVersionView } from "@/lib/library/types";

export type NameClashChoice = "replace" | "keep_both" | "cancel";

const APPLY_TO_ALL_FIELD = "library-name-clash-apply-to-all";

interface NameClashModalProps {
  /** The name of the upload that clashes with a file in the folder. */
  name: string;
  /** The file's newest version when it changed since the user chose Replace. */
  changedVersion?: number | null;
  /** That newest version, to name its author when it has one; only read with `changedVersion`. */
  changedBy?: LibraryVersionView | null;
  /** Offers "Apply to all" for the other files of the same upload. */
  showApplyToAll: boolean;
  onChoose: (choice: NameClashChoice, applyToAll: boolean) => void;
}

/** Asks what to do with an upload whose name a file in the folder has. */
export default function NameClashModal({
  name,
  changedVersion = null,
  changedBy = null,
  showApplyToAll,
  onChoose,
}: NameClashModalProps) {
  const t = useTranslations("library.upload.clash");
  const author = useLibraryVersionAuthor(useLibraryViewer());
  const [applyToAll, setApplyToAll] = useState(false);
  const choose = (choice: NameClashChoice) =>
    onChoose(choice, showApplyToAll && applyToAll);

  return (
    <Modal
      open
      onOpenChange={(open) => {
        if (!open) choose("cancel");
      }}
    >
      <Modal.Content width="sm">
        <Modal.Header
          icon={SvgFiles}
          title={changedVersion === null ? t("title") : t("changedTitle")}
          onClose={() => choose("cancel")}
        />
        <Modal.Body padding={2}>
          <Section gap={1} height="auto" alignItems="stretch">
            <Text as="p" font="main-ui-body" color="text-04">
              {changedVersion === null
                ? t("description", { name })
                : changedBy?.version === changedVersion &&
                    (changedBy.made_by_onyx || changedBy.created_by)
                  ? t("changedDescriptionBy", {
                      name,
                      version: changedVersion,
                      author: author(changedBy),
                    })
                  : t("changedDescription", { name, version: changedVersion })}
            </Text>
            {showApplyToAll && (
              <InputHorizontal
                withLabel={APPLY_TO_ALL_FIELD}
                title={t("applyToAll")}
              >
                <InputCheckbox
                  id={APPLY_TO_ALL_FIELD}
                  checked={applyToAll}
                  onCheckedChange={setApplyToAll}
                />
              </InputHorizontal>
            )}
          </Section>
        </Modal.Body>
        <Modal.Footer>
          <Section
            flexDirection="row"
            justifyContent="end"
            gap={0.5}
            height="auto"
            wrap
          >
            <Button prominence="secondary" onClick={() => choose("cancel")}>
              {t("cancel")}
            </Button>
            <Button prominence="secondary" onClick={() => choose("keep_both")}>
              {t("keepBoth")}
            </Button>
            <Button onClick={() => choose("replace")}>{t("replace")}</Button>
          </Section>
        </Modal.Footer>
      </Modal.Content>
    </Modal>
  );
}
