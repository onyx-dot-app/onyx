"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";
import { useTranslations } from "next-intl";
import {
  Button,
  Card,
  InputCheckbox,
  MessageCard,
  Text,
} from "@opal/components";
import { Content, InputHorizontal, Section } from "@opal/layouts";
import { SvgBlocks, SvgUploadCloud } from "@opal/icons";
import type { RichStr } from "@opal/types";
import { needsAttention } from "@/lib/plugins/needs";
import type { PluginUploadPreview } from "@/lib/plugins/types";
import { pluginUploadKind } from "@/lib/plugins/upload";
import {
  inspectPluginUpload,
  inspectSkillBundle,
  savePluginUpload,
  takenPluginName,
  type PluginUploadResult,
} from "@/lib/skills/api";
import type { PreparedSkillBundle } from "@/lib/skills/bundleUpload";
import {
  bundleCreationDraft,
  type SkillCreationDraft,
} from "@/lib/skills/creationDraft";
import PluginHookList from "@/sections/plugins/PluginHookList";
import PluginNeedList from "@/sections/plugins/PluginNeedList";
import SkillBundlePicker from "@/sections/skills/SkillBundlePicker";
import TakenNameField, { canUseName } from "@/sections/skills/TakenNameField";
import { FetchError, fetchErrorDetail } from "@/lib/fetcher";
import {
  CreatePage,
  type CreatePageChrome,
} from "@/sections/customize/CustomizePanel";
import PagedList from "@/sections/customize/PagedList";

type UploadStep =
  | { step: "pick"; bundle: PreparedSkillBundle | null }
  | { step: "skill"; bundle: PreparedSkillBundle }
  | {
      step: "plugin";
      bundle: PreparedSkillBundle;
      preview: PluginUploadPreview;
      saveAsNew: boolean;
      /** The new plugin name. Asked for once a name is taken. */
      name: string;
      takenNames: string[];
    };

/** A bundle that the file editor made, in place of a picked file. */
export interface ComposedBundle {
  bundle: PreparedSkillBundle;
  /** The page title while the preview shows. */
  title: string;
  /** Goes back to the files, which the editor keeps. */
  onBack: () => void;
}

interface UploadPluginFormProps {
  /** Upload a new version of this plugin instead of the plugin that the
   * manifest name picks. */
  pluginId?: string;
  /** Previews and saves this bundle. The form then has no file picker. */
  composed?: ComposedBundle;
  onClose: () => void;
  onContinueSkill: (draft: SkillCreationDraft) => void;
  onSaved: (result: PluginUploadResult, needsAttention: boolean) => void;
  page: CreatePageChrome;
}

interface PreviewSectionProps {
  title: string | RichStr;
  children: ReactNode;
}

function PreviewSection({ title, children }: PreviewSectionProps) {
  return (
    <Section gap={1} alignItems="stretch" height="auto">
      <Text as="p" font="main-ui-action" color="text-04">
        {title}
      </Text>
      {children}
    </Section>
  );
}

type PluginStep = Extract<UploadStep, { step: "plugin" }>;

interface PluginPreviewProps {
  step: PluginStep;
  busy: boolean;
  onChange: (step: PluginStep) => void;
  onSaveAsNewChange: (saveAsNew: boolean) => void;
}

function PluginPreview({
  step,
  busy,
  onChange,
  onSaveAsNewChange,
}: PluginPreviewProps) {
  const t = useTranslations("plugins.upload");
  const hooksCopy = useTranslations("plugins.hooks");
  const { preview, saveAsNew, name, takenNames } = step;
  const { target, manifest } = preview;
  const showSaveAsNew = target.kind === "new_version" || saveAsNew || busy;
  return (
    <Section gap={4} alignItems="stretch" height="auto">
      <Content
        icon={SvgBlocks}
        font="main-content-emphasis"
        title={manifest.name}
        description={manifest.description ?? undefined}
        badge={
          manifest.version
            ? { title: t("version", { version: manifest.version }) }
            : undefined
        }
      />
      <MessageCard
        variant="info"
        outerPadding={1}
        innerPadding={1}
        title={
          target.kind === "new_plugin"
            ? t("target.newPlugin", { name: name || target.plugin_name })
            : t(preview.unchanged ? "target.unchanged" : "target.newVersion", {
                name: target.plugin_name,
                version: target.version_number,
              })
        }
        bottomChildren={
          showSaveAsNew ? (
            <InputHorizontal
              withLabel
              title={t("saveAsNew.label")}
              description={t("saveAsNew.description")}
            >
              <InputCheckbox
                aria-label={t("saveAsNew.label")}
                checked={saveAsNew}
                disabled={busy}
                onCheckedChange={onSaveAsNewChange}
              />
            </InputHorizontal>
          ) : undefined
        }
      />
      {target.kind === "new_plugin" && takenNames.length > 0 && (
        <TakenNameField
          value={name}
          takenNames={takenNames}
          disabled={busy}
          onChange={(next) => onChange({ ...step, name: next })}
        />
      )}
      {preview.skills.length > 0 && (
        <PreviewSection
          title={t("sections.skills", { count: preview.skills.length })}
        >
          <PagedList items={preview.skills}>
            {(shown) =>
              shown.map((skill) => (
                <Card key={skill.path} padding={2}>
                  <Content
                    font="main-ui-action"
                    title={skill.name}
                    description={skill.description}
                  />
                  {skill.warnings.map((warning) => (
                    <Text
                      key={warning}
                      as="p"
                      font="secondary-body"
                      color="status-warning-05"
                    >
                      {warning}
                    </Text>
                  ))}
                </Card>
              ))
            }
          </PagedList>
        </PreviewSection>
      )}
      {preview.needs.length > 0 && (
        <PreviewSection
          title={t("sections.integrations", { count: preview.needs.length })}
        >
          <Text as="p" font="secondary-body" color="text-03">
            {preview.will_enable
              ? t("integrationsNote")
              : t("integrationsNoteOff")}
          </Text>
          <PluginNeedList needs={preview.needs} interactive={false} embedded />
        </PreviewSection>
      )}
      {preview.hooks.length > 0 && (
        <PreviewSection
          title={t("sections.hooks", { count: preview.hooks.length })}
        >
          <Text as="p" font="secondary-body" color="text-03">
            {hooksCopy("intro")}
          </Text>
          <PluginHookList hooks={preview.hooks} embedded />
        </PreviewSection>
      )}
      {manifest.unused_parts.length > 0 && (
        <PreviewSection title={t("sections.unused")}>
          <Text as="p" font="secondary-body" color="text-03">
            {manifest.unused_parts
              .map((part) => t(`unusedParts.${part}`))
              .join(", ")}
          </Text>
        </PreviewSection>
      )}
      {preview.warnings.length > 0 && (
        <MessageCard
          variant="warning"
          outerPadding={1}
          innerPadding={1}
          title={t("sections.warnings")}
          bottomChildren={
            <Section gap={1} alignItems="stretch" height="auto">
              {preview.warnings.map((warning) => (
                <Text key={warning} as="p" font="secondary-body">
                  {warning}
                </Text>
              ))}
            </Section>
          }
        />
      )}
    </Section>
  );
}

/** Uploads a plugin, or a new version of one, on its own page: pick, then a
 * preview of what Onyx will use, then save. */
export function UploadPluginForm({
  onClose,
  onContinueSkill,
  onSaved,
  pluginId,
  composed,
  page,
}: UploadPluginFormProps) {
  const t = useTranslations("plugins.upload");
  const editorCopy = useTranslations("plugins.editor");
  const [state, setState] = useState<UploadStep>({
    step: "pick",
    bundle: composed?.bundle ?? null,
  });
  // The editor's bundle is read as the form opens.
  const [busy, setBusy] = useState<"read" | "save" | null>(
    composed ? "read" : null
  );
  const [preparing, setPreparing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const mounted = useRef(true);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  // The editor's bundle is read once, when the form opens on it.
  const composedBundle = composed?.bundle;
  const readComposed = useRef(false);
  useEffect(() => {
    if (!composedBundle || readComposed.current) return;
    readComposed.current = true;
    void read(composedBundle, false);
  });

  function failure(caught: Error | null, fallback: string): string {
    if (caught instanceof FetchError)
      return fetchErrorDetail(caught) ?? fallback;
    return caught?.message || fallback;
  }

  // The name that the user typed for a taken name. Save as a New Plugin
  // reads the bundle again, and turning it on again brings the name back.
  const typedName = useRef<Pick<PluginStep, "name" | "takenNames"> | null>(
    null
  );

  async function read(bundle: PreparedSkillBundle, saveAsNew: boolean) {
    const typed = typedName.current;
    setBusy("read");
    setError(null);
    try {
      if ((await pluginUploadKind(bundle)) === "skill") {
        setState({ step: pluginId ? "pick" : "skill", bundle });
        if (pluginId) setError(t("skillOnly.notAVersion"));
        return;
      }
      const preview = await inspectPluginUpload(bundle.file, saveAsNew, {
        pluginId,
      });
      const { target } = preview;
      const takenNames =
        target.kind === "new_plugin" && target.name_taken
          ? [target.plugin_name]
          : [];
      const keepsTyped =
        typed !== null &&
        takenNames.length > 0 &&
        typed.takenNames.includes(target.plugin_name);
      setState({
        step: "plugin",
        bundle,
        preview,
        saveAsNew,
        name: keepsTyped ? typed.name : target.plugin_name,
        takenNames: keepsTyped ? typed.takenNames : takenNames,
      });
    } catch (caught) {
      setState({ step: "pick", bundle });
      setError(
        failure(caught instanceof Error ? caught : null, t("readFailed"))
      );
    } finally {
      setBusy(null);
    }
  }

  async function continueSkill(bundle: PreparedSkillBundle) {
    setBusy("read");
    setError(null);
    try {
      const contents = await inspectSkillBundle(bundle.file);
      onContinueSkill(bundleCreationDraft(bundle, contents));
    } catch (caught) {
      setError(
        failure(caught instanceof Error ? caught : null, t("readFailed"))
      );
    } finally {
      setBusy(null);
    }
  }

  async function save(step: PluginStep): Promise<void> {
    setBusy("save");
    setError(null);
    try {
      const result = await savePluginUpload(step.bundle.file, step.saveAsNew, {
        pluginId,
        name: step.takenNames.length > 0 ? step.name : undefined,
      });
      onSaved(
        result,
        result.enabled && needsAttention(result.plugin.plugin?.needs ?? [])
      );
    } catch (caught) {
      const taken = takenPluginName(caught);
      if (taken !== null && step.preview.target.kind === "new_plugin") {
        const next = {
          ...step,
          name: taken,
          takenNames: [...step.takenNames, taken],
        };
        typedName.current = next;
        setState(next);
        return;
      }
      setError(
        failure(caught instanceof Error ? caught : null, t("saveFailed"))
      );
    } finally {
      setBusy(null);
    }
  }

  const disabled = busy !== null || preparing;
  const nameBlocked =
    state.step === "plugin" &&
    state.takenNames.length > 0 &&
    !canUseName(state.name, state.takenNames);

  // The preview names the target, and before it the page it opened from.
  const addsVersion =
    state.step === "plugin"
      ? state.preview.target.kind === "new_version"
      : pluginId !== undefined;
  const title = composed
    ? composed.title
    : addsVersion
      ? t("versionTitle")
      : t("title");

  return (
    <CreatePage
      {...page}
      canLeave={() => !disabled}
      parts={{
        title,
        description: composed
          ? editorCopy("previewDescription")
          : t("description"),
        body: (
          <>
            {composed ? (
              busy === "read" && (
                <Text as="p" font="secondary-body" color="text-03">
                  {t("reading")}
                </Text>
              )
            ) : (
              <SkillBundlePicker
                value={state.bundle}
                compact={state.step !== "pick"}
                disabled={disabled}
                allowPlugin
                busyLabel={busy === "read" ? t("reading") : undefined}
                onPreparingChange={setPreparing}
                onChange={(next) => {
                  typedName.current = null;
                  if (mounted.current) void read(next, false);
                }}
                onError={(message) => {
                  setState({ step: "pick", bundle: null });
                  setError(message);
                }}
              />
            )}
            {/* Above the preview, where the user looks after a drop or Continue. */}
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
            {state.step === "pick" && !composed && (
              <Section gap={1} alignItems="stretch" height="auto">
                <Text as="p" font="main-ui-body" color="text-02">
                  {t("requirements.title")}
                </Text>
                {(["skills", "commands", "mcp", "hooks", "other"] as const).map(
                  (part) => (
                    <Text
                      key={part}
                      as="p"
                      font="secondary-body"
                      color="text-03"
                    >
                      {t(`requirements.${part}`)}
                    </Text>
                  )
                )}
              </Section>
            )}
            {state.step === "skill" && (
              <MessageCard
                variant="info"
                outerPadding={1}
                innerPadding={1}
                title={t("skillOnly.title")}
                description={t("skillOnly.description")}
              />
            )}
            {state.step === "plugin" && (
              <PluginPreview
                step={state}
                busy={disabled}
                onChange={(next) => {
                  typedName.current = next;
                  setState(next);
                }}
                onSaveAsNewChange={(saveAsNew) => {
                  setState({ ...state, saveAsNew });
                  void read(state.bundle, saveAsNew);
                }}
              />
            )}
          </>
        ),
        footer: (
          <>
            <Button
              prominence="secondary"
              disabled={disabled}
              onClick={onClose}
            >
              {t("cancel")}
            </Button>
            {composed && (
              <Button
                prominence="secondary"
                disabled={disabled}
                onClick={composed.onBack}
              >
                {editorCopy("back")}
              </Button>
            )}
            {state.step === "skill" ? (
              <Button
                disabled={disabled}
                onClick={() => void continueSkill(state.bundle)}
              >
                {t("skillOnly.continue")}
              </Button>
            ) : (
              <Button
                icon={SvgUploadCloud}
                disabled={disabled || state.step !== "plugin" || nameBlocked}
                onClick={() => state.step === "plugin" && void save(state)}
              >
                {busy === "save" ? t("saving") : t("save")}
              </Button>
            )}
          </>
        ),
      }}
    />
  );
}
