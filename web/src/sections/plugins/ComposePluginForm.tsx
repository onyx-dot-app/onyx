"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import useSWRImmutable from "swr/immutable";
import { Button, MessageCard } from "@opal/components";
import { Section } from "@opal/layouts";
import { IconLoader } from "@opal/loaders";
import {
  COMMAND_SKILLS_DIR,
  editorManifest,
  manifestField,
  starterPluginFiles,
} from "@/lib/plugins/upload";
import {
  packageBundleFiles,
  readBundleFiles,
  type BundleEditorFile,
  type PreparedSkillBundle,
} from "@/lib/skills/bundleUpload";
import type { PluginUploadResult } from "@/lib/skills/api";
import type { SkillCreationDraft } from "@/lib/skills/creationDraft";
import { SWR_KEYS } from "@/lib/swr-keys";
import {
  CreatePage,
  type CreatePageChrome,
} from "@/sections/customize/CustomizePanel";
import useUnsavedChangesGuard from "@/hooks/useUnsavedChangesGuard";
import UnsavedChangesModal from "@/sections/modals/UnsavedChangesModal";
import PluginFileEditor from "@/sections/plugins/PluginFileEditor";
import { UploadPluginForm } from "@/sections/plugins/UploadPluginForm";

/** The files of a stored bundle, without the command skills that Onyx writes
 * into it on each read. */
async function fetchBundleFiles(url: string): Promise<BundleEditorFile[]> {
  const response = await fetch(url);
  if (!response.ok)
    throw new Error(`Bundle request failed: ${response.status}`);
  return readBundleFiles(await response.blob(), (path) =>
    path.startsWith(`${COMMAND_SKILLS_DIR}/`)
  );
}

/** The unsaved files of each editor that closed with no save and no
 * discard, as on the browser's Back. The same editor opens on them again. */
export const unsavedPluginFiles = new Map<string, BundleEditorFile[]>();

interface ComposePluginFormProps {
  /** Edit the files of this version of a plugin. Without it, a plugin
   * starts from the starter files. */
  editing?: { pluginId: string; versionId: string };
  onClose: () => void;
  onContinueSkill: (draft: SkillCreationDraft) => void;
  onSaved: (result: PluginUploadResult, needsAttention: boolean) => void;
  page: CreatePageChrome;
}

/** Writes a plugin's files as text, then previews and saves them as an
 * upload does. */
export default function ComposePluginForm({
  editing,
  onClose,
  onContinueSkill,
  onSaved,
  page,
}: ComposePluginFormProps) {
  const t = useTranslations("plugins.editor");
  const uploadCopy = useTranslations("plugins.upload");
  const saved = useSWRImmutable<BundleEditorFile[], Error>(
    editing
      ? SWR_KEYS.pluginVersionBundle(editing.pluginId, editing.versionId)
      : null,
    fetchBundleFiles
  );
  const draftKey = editing ? `${editing.pluginId}:${editing.versionId}` : "new";
  const [edited, setEdited] = useState<BundleEditorFile[] | null>(
    () =>
      unsavedPluginFiles.get(draftKey) ??
      (editing ? null : starterPluginFiles())
  );
  const [bundle, setBundle] = useState<PreparedSkillBundle | null>(null);
  // The files hold typed text, so a leave with changes asks first.
  const [dirty, setDirty] = useState(() => unsavedPluginFiles.has(draftKey));
  const unsaved = useUnsavedChangesGuard({
    isDirty: dirty,
    onDiscard: () => {
      unsavedPluginFiles.delete(draftKey);
    },
  });
  const close = () => unsaved.requestLeave(onClose);
  const leaveModal = (
    <UnsavedChangesModal
      open={unsaved.confirmationOpen}
      onCancel={unsaved.cancelLeave}
      onDiscard={unsaved.discardAndLeave}
    />
  );
  const [packing, setPacking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const files = edited ?? saved.data ?? null;
  const title = t(editing ? "editTitle" : "title");

  async function preview(current: readonly BundleEditorFile[]) {
    const manifest = editorManifest(current);
    if (manifest === null) {
      setError(t("noManifest"));
      return;
    }
    setPacking(true);
    setError(null);
    try {
      const name = manifestField(manifest.text, "name") || "plugin";
      setBundle(await packageBundleFiles(`${name}.zip`, current));
    } catch (caught) {
      console.error("Failed to pack the plugin files", caught);
      setError(t("packFailed"));
    } finally {
      setPacking(false);
    }
  }

  if (bundle)
    return (
      <>
        <UploadPluginForm
          pluginId={editing?.pluginId}
          composed={{ bundle, title, onBack: () => setBundle(null) }}
          onClose={close}
          onContinueSkill={onContinueSkill}
          onSaved={(result, needsAttention) => {
            unsavedPluginFiles.delete(draftKey);
            onSaved(result, needsAttention);
          }}
          page={page}
        />
        {leaveModal}
      </>
    );

  return (
    <CreatePage
      {...page}
      canLeave={() => !packing}
      parts={{
        title,
        description: t("description"),
        body: (
          <>
            {files ? (
              <PluginFileEditor
                files={files}
                onChange={(next) => {
                  setEdited(next);
                  setDirty(true);
                  unsavedPluginFiles.set(draftKey, next);
                }}
                lockName={editing !== undefined}
                disabled={packing}
              />
            ) : saved.error ? (
              <MessageCard
                variant="error"
                outerPadding={1}
                innerPadding={1}
                title={t("loadFailed")}
              />
            ) : (
              <Section height="auto" className="min-h-40">
                <IconLoader />
              </Section>
            )}
            {error && (
              <Section role="alert" height="auto" alignItems="stretch">
                <MessageCard
                  variant="error"
                  outerPadding={1}
                  innerPadding={1}
                  title={error}
                />
              </Section>
            )}
            {leaveModal}
          </>
        ),
        footer: (
          <>
            <Button prominence="secondary" disabled={packing} onClick={close}>
              {uploadCopy("cancel")}
            </Button>
            <Button
              disabled={packing || files === null || files.length === 0}
              onClick={() => files && void preview(files)}
            >
              {t("continue")}
            </Button>
          </>
        ),
      }}
    />
  );
}
