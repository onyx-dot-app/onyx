"use client";

import { useState } from "react";
import { useSWRConfig } from "swr";
import { useTranslations } from "next-intl";
import {
  BasicModalFooter,
  Button,
  InputTypeIn,
  Modal,
  useModal,
} from "@opal/components";
import { useFocusOnMount } from "@opal/hooks";
import { SvgEdit } from "@opal/icons";
import { InputPadder, toast } from "@opal/layouts";
import { fetchErrorDetail } from "@/lib/fetcher";
import {
  HOSTED_PAGE_TITLE_MAX_CHARS,
  setHostedPageDetails,
} from "@/lib/hostedPages/svc";
import { SWR_KEYS } from "@/lib/swr-keys";

interface EditPageDetailsModalProps {
  artifactId: string;
  /** The title that the page shows now. */
  title: string;
  /** Called with the title that the server took. */
  onSaved: (title: string) => void;
}

/** The details dialog of the user's own hosted page. Mount it in a
 * `useCreateModal` `Provider`, outside the page's SWR cache: the sidebar's
 * pinned list is in the app's. */
export default function EditPageDetailsModal({
  artifactId,
  title,
  onSaved,
}: EditPageDetailsModalProps) {
  const t = useTranslations("chat.hostedPage");
  const modal = useModal();
  const { mutate } = useSWRConfig();
  const focusOnMount = useFocusOnMount<HTMLInputElement>();
  const [value, setValue] = useState(title);
  const [saving, setSaving] = useState(false);
  const newTitle = value.trim();
  const canSave = newTitle !== "" && newTitle !== title && !saving;

  const save = async () => {
    setSaving(true);
    try {
      await setHostedPageDetails(artifactId, { title: newTitle });
    } catch (cause) {
      toast.error(fetchErrorDetail(cause) ?? t("editDetailsModal.error"));
      setSaving(false);
      return;
    }
    onSaved(newTitle);
    void mutate(SWR_KEYS.pinnedHostedPages);
    modal.toggle(false);
  };

  return (
    <Modal open={modal.isOpen} onOpenChange={modal.toggle}>
      <Modal.Content width="sm">
        <Modal.Header
          icon={SvgEdit}
          title={t("editDetailsModal.title")}
          onClose={() => modal.toggle(false)}
        />
        <Modal.Body twoTone={false} padding={2} alignItems="stretch">
          <InputPadder>
            <InputTypeIn
              ref={focusOnMount}
              aria-label={t("editDetailsModal.titleField.label")}
              maxLength={HOSTED_PAGE_TITLE_MAX_CHARS}
              loading={saving}
              value={value}
              onChange={(event) => setValue(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter" && canSave) void save();
              }}
            />
          </InputPadder>
        </Modal.Body>
        <Modal.Footer>
          <BasicModalFooter
            cancel={
              <Button
                prominence="secondary"
                onClick={() => modal.toggle(false)}
              >
                {t("editDetailsModal.cancelButton.label")}
              </Button>
            }
            submit={
              <Button disabled={!canSave} onClick={() => void save()}>
                {t("editDetailsModal.saveButton.label")}
              </Button>
            }
          />
        </Modal.Footer>
      </Modal.Content>
    </Modal>
  );
}
