"use client";

import type {
  SkillBundleFile,
  SkillVersionResponse,
} from "@onyx-ai/shared/api";
import { useEffect, useRef, useState } from "react";
import { useFormatter, useTranslations } from "next-intl";
import { Button, MessageCard, Text } from "@opal/components";
import { Section, toast } from "@opal/layouts";
import { SvgDownload, SvgEdit, SvgHistory } from "@opal/icons";
import {
  composeSkillMarkdown,
  parseSkillMarkdown,
} from "@/lib/customize/skillMarkdown";
import {
  downloadPluginVersion,
  isSkillVersionStale,
  patchPlugin,
  removePluginFile,
  uploadPluginFiles,
} from "@/lib/skills/api";
import type { PreparedSkillFilesUpload } from "@/lib/skills/bundleUpload";
import { useSkillLimitCopy } from "@/lib/skills/hooks";
import { SWR_KEYS } from "@/lib/swr-keys";
import type { SkillEditableDetail } from "@/lib/skills/types";
import { type InstructionsDisplayMode } from "@/sections/skills/InstructionsDisplayModeToggle";
import SkillVersionPicker from "@/sections/skills/SkillVersionPicker";
import useSkillVersionActions from "@/sections/skills/useSkillVersionActions";
import SkillBundleEditor, {
  bundleFiles,
  uploadPaths,
} from "@/sections/customize/SkillBundleEditor";

/** The versions of the tab's picker, for an editor and a reader alike. */
interface SkillContentsVersions {
  /** Every version the user may read, for the picker. */
  versions?: readonly SkillVersionResponse[];
  /** The version on show: another one is read-only; null shows the base
   * one, the current one for an editor and the one a reader runs. */
  shownVersionId: string | null;
  /** Shows a version; null shows the base one. */
  onVersionChange: (versionId: string | null) => void;
  /** The versions failed to load: the tab offers Retry. */
  versionsFailed: boolean;
  refreshVersions: () => Promise<SkillVersionResponse[] | undefined>;
}

/** What an editor of the skill gets: Edit and Save version, the version
 * picker, Restore, Publish update and Download. */
interface SkillContentsEdit extends SkillContentsVersions {
  kind: "edit";
  detail: SkillEditableDetail;
  /** The content cannot change, so Edit is hidden. */
  locked: boolean;
  editing: boolean;
  onEditingChange: (editing: boolean) => void;
  /** Tells the page whether there are unsaved edits, for its leave guard. */
  onDirtyChange: (dirty: boolean) => void;
  /** Runs `leave` now, or after the user confirms losing unsaved edits. */
  confirmLeave: (leave: () => void) => void;
  /** Reloads the skill; resolves to whether the newest version loaded. */
  onSaved: () => Promise<boolean>;
  /** The author or an organization-wide manager: may publish an update. */
  canPublish: boolean;
}

/** What a user who can see the skill but not edit it gets: Download and the
 * versions, read-only. Picking a version only shows it; the version the user
 * runs does not change. */
interface SkillContentsView extends SkillContentsVersions {
  kind: "view";
  /** The plugin whose versions these are: the skill's own, or the plugin
   * that holds it. */
  pluginId: string;
  /** The version the user runs. */
  runsVersionId: string | null;
  /** The URL of a file's text in a version. */
  fileUrlAt: (versionId: string, path: string) => string;
  /** A plugin's skill: Download saves the whole plugin version, so the
   * button and the file name the plugin. */
  bundle?: { name: string; label: string };
}

interface SkillContentsTabProps {
  name: string;
  description: string;
  versionNumber: number | null;
  instructions: string | undefined;
  /** The supporting files; null when they are not known, such as while
   * they load: the tab then shows SKILL.md with no file list. */
  files: readonly SkillBundleFile[] | null;
  /** The URL of a file's text in the version the user runs. An editor reads
   * the files of the version on show instead. */
  fileUrl: (path: string) => string;
  /** An editor's tools, or a reader's versions and Download. Absent: the
   * tab is read-only with no versions, as for a built-in. */
  mode?: SkillContentsEdit | SkillContentsView;
}

/** What the user started from: each save step is based on `versionId`, so a
 * newer save by someone else is refused instead of overwritten. */
interface EditBase {
  versionId: string | null;
  description: string;
  instructions: string;
  text: string;
}

function editBaseOf(detail: SkillEditableDetail): EditBase {
  return {
    versionId: detail.current_version_id,
    description: detail.description,
    instructions: detail.instructions_markdown.trimEnd(),
    text: composeSkillMarkdown({
      name: detail.name,
      description: detail.description,
      instructions: detail.instructions_markdown,
    }),
  };
}

/** The Contents tab: the files of the skill beside a viewer. Edit changes the
 * same view in place, and Save version saves the changes. */
export default function SkillContentsTab({
  name,
  description,
  versionNumber,
  instructions,
  files,
  fileUrl,
  mode,
}: SkillContentsTabProps) {
  const edit = mode?.kind === "edit" ? mode : undefined;
  const view = mode?.kind === "view" ? mode : undefined;
  const editing = edit?.editing ?? false;
  const shownVersionId = edit?.shownVersionId ?? null;
  const t = useTranslations("customize.skillPage.contents");
  const skillCopy = useTranslations("skills");
  const versionsCopy = useTranslations("skills.modals.versions");
  const { describeError } = useSkillLimitCopy();
  // Unset: the source while editing, the rendered text otherwise.
  const [chosenMode, setMode] = useState<InstructionsDisplayMode | null>(null);
  const displayMode = chosenMode ?? (editing ? "raw" : "rendered");
  const [base, setBase] = useState<EditBase | null>(null);
  const [draft, setDraft] = useState<string | null>(null);
  const [added, setAdded] = useState<PreparedSkillFilesUpload[]>([]);
  const [removed, setRemoved] = useState<ReadonlySet<string>>(new Set());
  const [preparing, setPreparing] = useState(false);
  const [saving, setSaving] = useState(false);
  // Paths a save uploaded, so a retry can still remove one of them.
  const uploadedPaths = useRef<Set<string>>(new Set());
  // A save that ends after the user left must not navigate back here.
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  // The older version on show; null once the user leaves it or the tab. A
  // restore goes to the current version only if the user still views it.
  const viewing = useRef<string | null>(shownVersionId);
  useEffect(() => {
    viewing.current = shownVersionId;
    return () => {
      viewing.current = null;
    };
  }, [shownVersionId]);

  if (edit?.editing && base === null) setBase(editBaseOf(edit.detail));

  const original = composeSkillMarkdown({
    name,
    description,
    instructions: instructions ?? "",
  });
  const text = draft ?? base?.text ?? original;
  const dirty =
    editing &&
    ((draft !== null && draft !== base?.text) ||
      added.length > 0 ||
      removed.size > 0);

  const onDirtyChange = edit?.onDirtyChange;
  useEffect(() => {
    onDirtyChange?.(dirty);
  }, [dirty, onDirtyChange]);

  const listed = files && bundleFiles(files, added, removed);
  // The current view follows the loaded detail, not a list that may still
  // be revalidating after a save.
  const shownVersion = edit?.versions?.find(
    (version) =>
      version.id === (shownVersionId ?? edit.detail.current_version_id)
  );
  const viewingOlder = shownVersionId !== null;
  const versionActions = useSkillVersionActions({
    skill: edit?.detail,
    versions: edit?.versions ?? [],
    canPublish: edit?.canPublish ?? false,
    // Like the version picker, Download and Edit in the toolbar.
    publishSize: "lg",
    // Reloads the skill after a restore or a publish; a restore shows the
    // current version only once it loaded.
    onChanged: async () => {
      const loaded = (await edit?.onSaved()) ?? false;
      if (!loaded) toast.error(t("loadFailed"));
      return loaded;
    },
    refreshVersions: edit?.refreshVersions ?? (async () => undefined),
    // Staged files are dropped with the text: they were based on the version
    // that was refused. A failed load keeps them for another Reload.
    reloadStale: async () => {
      const loaded = (await edit?.onSaved()) ?? false;
      if (loaded) reset();
      else toast.error(t("reloadFailed"));
      return loaded;
    },
  });
  const filesVersionId = shownVersionId ?? edit?.detail.current_version_id;
  const viewShownId = view?.shownVersionId ?? null;
  const savedFileUrl =
    edit && filesVersionId
      ? (path: string) =>
          SWR_KEYS.pluginVersionFile(edit.detail.id, filesVersionId, path)
      : view && viewShownId
        ? (path: string) => view.fileUrlAt(viewShownId, path)
        : fileUrl;
  const viewVersion = view?.versions?.find(
    (version) => version.id === (viewShownId ?? view.runsVersionId)
  );
  const versioning = edit ?? view;
  const versionsFailedNotice = versioning?.versionsFailed && !editing && (
    <Section alignItems="start" gap={2} height="auto">
      <MessageCard variant="error" title={versionsCopy("loadError.title")} />
      <Button
        prominence="secondary"
        onClick={() => void versioning.refreshVersions()}
      >
        {t("retry")}
      </Button>
    </Section>
  );
  const format = useFormatter();
  // A reader's picker marks the version they run, apart from the current
  // and the published one where those differ.
  const viewLabels = {
    details: (version: SkillVersionResponse) =>
      [
        version.manifest_version ?? null,
        version.created_by_email ?? versionsCopy("unknownAuthor"),
        format.dateTime(new Date(version.created_at), {
          dateStyle: "medium",
          timeStyle: "short",
        }),
      ]
        .filter((part): part is string => part !== null)
        .join(" · "),
    badges: (version: SkillVersionResponse) => [
      ...(version.id === view?.runsVersionId
        ? [{ title: versionsCopy("yoursBadge"), color: "success" as const }]
        : []),
      ...(version.is_current
        ? [{ title: versionsCopy("currentBadge"), color: "info" as const }]
        : []),
      ...(version.review_status === "published" &&
      version.id !== view?.runsVersionId
        ? [
            {
              title: versionsCopy("status.published"),
              color: "default" as const,
            },
          ]
        : []),
    ],
  };

  const preview = editing
    ? (() => {
        const parsed = parseSkillMarkdown(text);
        return parsed.ok ? parsed.instructions : text;
      })()
    : (instructions ?? "");

  function reset(): void {
    setBase(null);
    setDraft(null);
    setAdded([]);
    setRemoved(new Set());
    setMode(null);
    uploadedPaths.current = new Set();
  }

  function startEditing(): void {
    reset();
    edit?.onEditingChange(true);
  }

  function stopEditing(): void {
    reset();
    edit?.onEditingChange(false);
  }

  function add(upload: PreparedSkillFilesUpload): void {
    if (upload.containsSkillMd) {
      toast.error(t("errors.skillMd"));
      return;
    }
    setAdded((current) => [...current, upload]);
    const paths = new Set(uploadPaths(upload));
    setRemoved(
      (current) => new Set([...current].filter((path) => !paths.has(path)))
    );
  }

  function remove(path: string): void {
    setRemoved((current) => new Set([...current, path]));
  }

  async function save(): Promise<void> {
    if (!edit || !base || saving) return;
    const { detail, onSaved } = edit;
    const parsed = parseSkillMarkdown(text);
    if (!parsed.ok) {
      toast.error(t(`errors.${parsed.error}`));
      return;
    }
    if (parsed.name !== detail.name) {
      toast.error(t("errors.name", { name: detail.name }));
      return;
    }
    setSaving(true);
    let versionId = base.versionId;
    try {
      if (
        parsed.description !== base.description ||
        parsed.instructions !== base.instructions
      ) {
        const updated = await patchPlugin(detail.id, {
          description: parsed.description,
          instructions_markdown: parsed.instructions,
          base_version_id: versionId,
        });
        versionId = updated.current_version_id;
        const saved: EditBase = {
          versionId,
          description: parsed.description,
          instructions: parsed.instructions,
          text,
        };
        setBase(saved);
      }
      const uploads = added.filter((upload) =>
        uploadPaths(upload).some((path) => !removed.has(path))
      );
      const present = new Set([
        ...(files ?? []).map((file) => file.path),
        ...uploadedPaths.current,
      ]);
      for (const upload of uploads) {
        const updated = await uploadPluginFiles(
          detail.id,
          upload.file,
          versionId
        );
        versionId = updated.current_version_id;
        uploadPaths(upload).forEach((path) => {
          present.add(path);
          uploadedPaths.current.add(path);
        });
        setAdded((current) => current.filter((item) => item !== upload));
        setBase((current) => current && { ...current, versionId });
      }
      for (const path of removed) {
        if (!present.has(path)) continue;
        const updated = await removePluginFile(detail.id, path, versionId);
        versionId = updated.current_version_id;
        setRemoved(
          (current) => new Set([...current].filter((item) => item !== path))
        );
        setBase((current) => current && { ...current, versionId });
      }
      toast.success(skillCopy("editor.toasts.saved", { name: detail.name }));
      if (mounted.current) stopEditing();
      // The rest of the page shows the saved skill even after the user left.
      await onSaved();
    } catch (error) {
      // The steps that finished are kept; Save tries only the rest. The page
      // shows the version and files those steps saved.
      if (versionId !== base.versionId) await onSaved();
      if (isSkillVersionStale(error)) versionActions.markStale();
      else
        toast.error(
          describeError(error, skillCopy("editor.toasts.saveFailed"))
        );
    } finally {
      setSaving(false);
    }
  }

  return (
    <SkillBundleEditor
      files={listed}
      editing={editing}
      text={editing ? text : original}
      onTextChange={setDraft}
      preview={preview}
      mode={displayMode}
      onModeChange={setMode}
      busy={saving}
      onAdd={add}
      onRemove={remove}
      onPreparingChange={setPreparing}
      addedFileNote={t("addedFile")}
      savedFileUrl={savedFileUrl}
      // A reader's controls sit alone above the card; an editor's join the
      // version picker, Download and Edit.
      header={
        view && !edit
          ? (controls) => (
              <>
                <Section
                  flexDirection="row"
                  justifyContent="between"
                  alignItems="center"
                  height="auto"
                  gap={1}
                >
                  {view.versions && viewVersion ? (
                    <SkillVersionPicker
                      versions={view.versions}
                      shown={viewVersion}
                      currentVersionId={
                        view.versions.find((version) => version.is_current)
                          ?.id ?? null
                      }
                      runsVersionId={view.runsVersionId}
                      labels={viewLabels}
                      onPick={(versionId) =>
                        view.onVersionChange(
                          versionId === view.runsVersionId ? null : versionId
                        )
                      }
                    />
                  ) : (
                    <Text font="main-ui-action" color="text-04">
                      {versionNumber === null
                        ? ""
                        : versionsCopy("versionLabel", {
                            number: versionNumber,
                          })}
                    </Text>
                  )}
                  <Section
                    flexDirection="row"
                    justifyContent="end"
                    width="auto"
                    height="auto"
                    gap={0.5}
                  >
                    {controls}
                    {viewVersion && (
                      <Button
                        prominence="tertiary"
                        icon={SvgDownload}
                        aria-label={view.bundle?.label ?? t("download")}
                        tooltip={view.bundle?.label ?? t("download")}
                        onClick={() =>
                          downloadPluginVersion(
                            view.pluginId,
                            view.bundle?.name ?? name,
                            viewVersion
                          )
                        }
                      />
                    )}
                  </Section>
                </Section>
                {versionsFailedNotice}
              </>
            )
          : edit
            ? (controls) => (
                <>
                  {edit && (
                    <Section
                      flexDirection="row"
                      justifyContent="between"
                      alignItems="center"
                      height="auto"
                      gap={1}
                    >
                      {edit.versions && shownVersion && !editing ? (
                        <Section
                          flexDirection="row"
                          justifyContent="start"
                          alignItems="center"
                          width="auto"
                          height="auto"
                          gap={1}
                        >
                          <SkillVersionPicker
                            versions={edit.versions}
                            shown={shownVersion}
                            currentVersionId={edit.detail.current_version_id}
                            labels={versionActions}
                            onPick={edit.onVersionChange}
                          />
                          {!viewingOlder && versionActions.publishControl}
                          {!viewingOlder && versionActions.reviewNotice}
                        </Section>
                      ) : (
                        <Text font="main-ui-action" color="text-04">
                          {versionNumber === null
                            ? ""
                            : t("currentVersion", { number: versionNumber })}
                        </Text>
                      )}
                      <Section
                        flexDirection="row"
                        justifyContent="end"
                        width="auto"
                        height="auto"
                        gap={0.5}
                      >
                        {controls}
                        {shownVersion && !editing && (
                          <Button
                            prominence="tertiary"
                            icon={SvgDownload}
                            aria-label={t("download")}
                            tooltip={t("download")}
                            onClick={() =>
                              downloadPluginVersion(
                                edit.detail.id,
                                name,
                                shownVersion
                              )
                            }
                          />
                        )}
                        {!edit.locked &&
                          !viewingOlder &&
                          (editing ? (
                            <>
                              <Button
                                prominence="secondary"
                                disabled={saving}
                                onClick={() => edit.confirmLeave(stopEditing)}
                              >
                                {t("cancel")}
                              </Button>
                              <Button
                                disabled={
                                  !dirty ||
                                  saving ||
                                  preparing ||
                                  versionActions.disabled
                                }
                                onClick={() => void save()}
                              >
                                {saving ? t("saving") : t("saveVersion")}
                              </Button>
                            </>
                          ) : (
                            <Button
                              prominence="secondary"
                              icon={SvgEdit}
                              onClick={startEditing}
                            >
                              {t("edit")}
                            </Button>
                          ))}
                      </Section>
                    </Section>
                  )}

                  {edit?.locked && (
                    <Text as="p" font="secondary-body" color="text-03">
                      {versionsCopy("locked")}
                    </Text>
                  )}

                  {edit && viewingOlder && shownVersion && (
                    <Section
                      flexDirection="row"
                      justifyContent="between"
                      alignItems="center"
                      height="auto"
                      gap={1}
                    >
                      <Text font="secondary-body" color="text-03">
                        {t("olderVersion", {
                          number: shownVersion.version_number,
                        })}
                      </Text>
                      <Section
                        flexDirection="row"
                        justifyContent="end"
                        width="auto"
                        height="auto"
                        gap={0.5}
                      >
                        {!edit.locked && (
                          <Button
                            prominence="secondary"
                            size="sm"
                            icon={SvgHistory}
                            disabled={versionActions.disabled}
                            aria-label={versionsCopy("restore.ariaLabel", {
                              number: shownVersion.version_number,
                            })}
                            onClick={() =>
                              void versionActions
                                .restore(shownVersion)
                                .then((restored) => {
                                  if (
                                    restored &&
                                    viewing.current === shownVersion.id
                                  )
                                    edit.onVersionChange(null);
                                })
                            }
                          >
                            {versionsCopy("restore.label")}
                          </Button>
                        )}
                        <Button
                          prominence="tertiary"
                          size="sm"
                          onClick={() => edit.onVersionChange(null)}
                        >
                          {t("backToCurrent")}
                        </Button>
                      </Section>
                    </Section>
                  )}

                  {versionsFailedNotice}

                  {versionActions.staleNotice}
                </>
              )
            : undefined
      }
    />
  );
}
