"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { Button, MessageCard, Text, useCreateModal } from "@opal/components";
import { SvgUploadCloud } from "@opal/icons";
import { inspectSkillBundle, uploadSkillBundles } from "@/lib/skills/api";
import type { PreparedSkillBundle } from "@/lib/skills/bundleUpload";
import type { SkillCreationDraft } from "@/lib/skills/creationDraft";
import SkillBundlePicker from "@/sections/skills/SkillBundlePicker";
import { Section } from "@opal/layouts";
import ShareSkillModal from "@/sections/modals/skills/ShareSkillModal";
import SkillSharingSummary from "@/sections/skills/SkillSharingSummary";
import {
  emptySkillSharingDraft,
  serializeSkillSharing,
  type SkillSharingDraft,
} from "@/lib/skills/sharing";
import type { GitHubSkillsImportResult } from "@/lib/skills/types";
import { useUser } from "@/providers/UserProvider";
import { usePermissionAuthority } from "@/lib/permissions/hooks";
import { useNameInUseCopy } from "@/lib/skills/hooks";
import { Permission } from "@/lib/types";
import {
  CreatePage,
  type CreatePageChrome,
} from "@/sections/customize/CustomizePanel";

interface CreateSkillFormProps {
  onRequestClose: () => void;
  onContinue: (draft: SkillCreationDraft) => void;
  /** Refreshes the skills after an upload of several skills. */
  onImported?: () => void;
  page: CreatePageChrome;
}

/** Uploads a skill on its own page: one SKILL.md, ZIP or folder continues to the
 * editor; several ZIPs import at once. */
export function CreateSkillForm({
  onRequestClose,
  onContinue,
  onImported,
  page,
}: CreateSkillFormProps) {
  const t = useTranslations("skills.modals");
  const nameInUseCopy = useNameInUseCopy();
  const [bundle, setBundle] = useState<PreparedSkillBundle | null>(null);
  const [preparing, setPreparing] = useState(false);
  const [inspecting, setInspecting] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const busy = preparing || inspecting;
  const { user } = useUser();
  const { isGlobalHolder: isOrganizationManager } = usePermissionAuthority(
    Permission.MANAGE_PLUGINS
  );
  const [batchFiles, setBatchFiles] = useState<File[]>([]);
  const [result, setResult] = useState<GitHubSkillsImportResult | null>(null);
  const [sharing, setSharing] = useState<SkillSharingDraft | null>(null);
  const sharingModal = useCreateModal();
  const sharingDraft =
    sharing ??
    emptySkillSharingDraft(
      t("create.batch.title"),
      user ? { id: user.id, email: user.email } : null
    );

  function reset() {
    setBundle(null);
    setBatchFiles([]);
    setSharing(null);
    setResult(null);
    setErrorMessage(null);
  }

  function handleClose() {
    if (busy) return;
    onRequestClose();
  }

  async function handleContinue() {
    if (busy || result || (!bundle && batchFiles.length === 0)) return;
    if (batchFiles.length > 0) {
      setInspecting(true);
      setErrorMessage(null);
      try {
        const imported = await uploadSkillBundles(
          batchFiles,
          sharing
            ? serializeSkillSharing(sharing, isOrganizationManager)
            : undefined
        );
        setResult(imported);
        if (imported.imported.length > 0) onImported?.();
      } catch (error) {
        setErrorMessage(
          error instanceof Error ? error.message : t("create.readError.message")
        );
      } finally {
        setInspecting(false);
      }
      return;
    }
    if (!bundle) return;
    setInspecting(true);
    setErrorMessage(null);
    try {
      const contents = await inspectSkillBundle(bundle.file);
      const draft: SkillCreationDraft = {
        contents,
        upload: {
          file: bundle.file,
          displayName: bundle.displayName,
          entries: contents.files,
          containsSkillMd: true,
        },
      };
      reset();
      onContinue(draft);
    } catch (error) {
      console.error("Failed to inspect skill bundle", error);
      setErrorMessage(
        error instanceof Error ? error.message : t("create.readError.message")
      );
    } finally {
      setInspecting(false);
    }
  }

  return (
    <>
      <CreatePage
        {...page}
        canLeave={() => !busy}
        parts={{
          title: t("create.header.title"),
          description: t("create.header.description"),
          body: (
            <>
              {!result && (
                <SkillBundlePicker
                  value={bundle}
                  disabled={inspecting}
                  onPreparingChange={setPreparing}
                  onChange={(nextBundle) => {
                    setBundle(nextBundle);
                    setBatchFiles([]);
                    setErrorMessage(null);
                  }}
                  onBatchChange={
                    onImported
                      ? (files) => {
                          setBatchFiles(files);
                          setBundle(null);
                          setErrorMessage(null);
                        }
                      : undefined
                  }
                  onError={(message) => {
                    setBundle(null);
                    setBatchFiles([]);
                    setErrorMessage(message);
                  }}
                />
              )}
              {!result && batchFiles.length > 0 && (
                <SkillSharingSummary
                  title={t("create.batch.selected", {
                    count: batchFiles.length,
                  })}
                  draft={sharingDraft}
                  count={batchFiles.length}
                  configureLabel={t("importGithub.sharing.configureButton")}
                  disabled={busy}
                  onConfigure={() => sharingModal.toggle(true)}
                >
                  <Section height="auto" className="max-h-24 overflow-y-auto">
                    <Text font="secondary-body" color="text-03">
                      {batchFiles.map((file) => file.name).join(", ")}
                    </Text>
                  </Section>
                </SkillSharingSummary>
              )}
              {result && (
                <Section gap={2} height="auto" alignItems="stretch">
                  <MessageCard
                    variant={
                      result.imported.length === 0
                        ? "error"
                        : result.not_imported.length > 0
                          ? "warning"
                          : "success"
                    }
                    title={t("create.batch.result", {
                      imported: result.imported.length,
                      failed: result.not_imported.length,
                    })}
                  />
                  {result.imported.map(({ skill }) => (
                    <Text key={skill.id} font="secondary-body">
                      {skill.name_in_use
                        ? t("create.batch.failure", {
                            name: skill.name,
                            reason: nameInUseCopy(skill.name_in_use),
                          })
                        : skill.name}
                    </Text>
                  ))}
                  {result.not_imported.map((item) => (
                    <Text
                      key={item.path}
                      font="secondary-body"
                      color="status-error-05"
                    >
                      {t("create.batch.failure", {
                        name: item.name,
                        reason: item.reason,
                      })}
                    </Text>
                  ))}
                </Section>
              )}
              {!result && (
                <div className="mt-3">
                  <Text as="p" font="main-ui-body" color="text-02">
                    {t("create.requirements.title")}
                  </Text>
                  <ul className="mt-1 list-disc space-y-1 ps-5">
                    <Text as="li" font="secondary-body" color="text-03">
                      {t("create.requirements.frontmatter")}
                    </Text>
                    <Text as="li" font="secondary-body" color="text-03">
                      {t("create.requirements.zip")}
                    </Text>
                    <Text as="li" font="secondary-body" color="text-03">
                      {onImported
                        ? t("create.batch.requirement")
                        : t("create.requirements.singleSkill")}
                    </Text>
                  </ul>
                </div>
              )}
              {errorMessage && (
                <div role="alert" className="mt-2">
                  <Text as="p" font="secondary-body" color="status-error-05">
                    {errorMessage}
                  </Text>
                </div>
              )}
            </>
          ),
          footer: (
            <>
              {result ? (
                <Button onClick={handleClose}>
                  {t("importGithub.doneButton.label")}
                </Button>
              ) : (
                <>
                  <Button
                    prominence="secondary"
                    disabled={busy}
                    onClick={handleClose}
                  >
                    {t("create.cancelButton.label")}
                  </Button>
                  <Button
                    disabled={busy || (!bundle && batchFiles.length === 0)}
                    onClick={() => void handleContinue()}
                    icon={SvgUploadCloud}
                  >
                    {inspecting
                      ? batchFiles.length > 0
                        ? t("importGithub.submitButton.importingLabel")
                        : t("create.continueButton.loadingLabel")
                      : batchFiles.length > 0
                        ? t("importGithub.submitButton.importLabel", {
                            count: batchFiles.length,
                          })
                        : t("create.continueButton.label")}
                  </Button>
                </>
              )}
            </>
          ),
        }}
      />
      <sharingModal.Provider>
        <ShareSkillModal
          mode="create"
          open
          draft={sharingDraft}
          onSaveDraft={setSharing}
          onClose={() => sharingModal.toggle(false)}
        />
      </sharingModal.Provider>
    </>
  );
}
