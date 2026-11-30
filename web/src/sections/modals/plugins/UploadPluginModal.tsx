"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";
import { useTranslations } from "next-intl";
import {
  Button,
  Card,
  InputCheckbox,
  MessageCard,
  Modal,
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
import type { SkillCreationDraft } from "@/lib/skills/creationDraft";
import PluginNeedList from "@/sections/plugins/PluginNeedList";
import SkillBundlePicker from "@/sections/skills/SkillBundlePicker";
import TakenNameField, { canUseName } from "@/sections/skills/TakenNameField";
import { FetchError, fetchErrorDetail } from "@/lib/fetcher";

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

interface UploadPluginModalProps {
  open: boolean;
  /** Upload a new version of this plugin instead of the plugin that the
   * manifest name picks. */
  pluginId?: string;
  onClose: () => void;
  onContinueSkill: (draft: SkillCreationDraft) => void;
  onSaved: (result: PluginUploadResult, needsAttention: boolean) => void;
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

interface PluginPreviewProps {
  preview: PluginUploadPreview;
  saveAsNew: boolean;
  name: string;
  takenNames: string[];
  busy: boolean;
  onSaveAsNewChange: (saveAsNew: boolean) => void;
  onNameChange: (name: string) => void;
}

function PluginPreview({
  preview,
  saveAsNew,
  name,
  takenNames,
  busy,
  onSaveAsNewChange,
  onNameChange,
}: PluginPreviewProps) {
  const t = useTranslations("plugins.upload");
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
          onChange={onNameChange}
        />
      )}
      {preview.name_conflicts.length > 0 && (
        <MessageCard
          variant="warning"
          outerPadding={1}
          innerPadding={1}
          title={t(
            preview.target.kind === "new_version" ? "willClash" : "willBeOff",
            { names: preview.name_conflicts.join(", ") }
          )}
        />
      )}
      {preview.skills.length > 0 && (
        <PreviewSection
          title={t("sections.skills", { count: preview.skills.length })}
        >
          {preview.skills.map((skill) => (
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
          ))}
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
          <PluginNeedList needs={preview.needs} interactive={false} />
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

function UploadPluginModalContent({
  onClose,
  onContinueSkill,
  onSaved,
  pluginId,
  onBusyChange,
}: Omit<UploadPluginModalProps, "open"> & {
  onBusyChange: (busy: boolean) => void;
}) {
  const t = useTranslations("plugins.upload");
  const [state, setState] = useState<UploadStep>({
    step: "pick",
    bundle: null,
  });
  const [busy, setBusyState] = useState<"read" | "save" | null>(null);
  const [preparing, setPreparing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const mounted = useRef(true);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  function setBusy(next: "read" | "save" | null) {
    setBusyState(next);
    onBusyChange(next !== null);
  }

  function failure(caught: Error | null, fallback: string): string {
    if (caught instanceof FetchError)
      return fetchErrorDetail(caught) ?? fallback;
    return caught?.message || fallback;
  }

  async function read(bundle: PreparedSkillBundle, saveAsNew: boolean) {
    setBusy("read");
    setError(null);
    try {
      if ((await pluginUploadKind(bundle)) === "skill") {
        if (pluginId) {
          setState({ step: "pick", bundle });
          setError(t("skillOnly.notAVersion"));
          return;
        }
        setState({ step: "skill", bundle });
        return;
      }
      const preview = await inspectPluginUpload(bundle.file, saveAsNew, {
        pluginId,
      });
      const { target } = preview;
      setState({
        step: "plugin",
        bundle,
        preview,
        saveAsNew,
        name: target.plugin_name,
        takenNames:
          target.kind === "new_plugin" && target.name_taken
            ? [target.plugin_name]
            : [],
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
      onContinueSkill({
        contents,
        upload: {
          file: bundle.file,
          displayName: bundle.displayName,
          entries: contents.files,
          containsSkillMd: true,
        },
      });
    } catch (caught) {
      setError(
        failure(caught instanceof Error ? caught : null, t("readFailed"))
      );
    } finally {
      setBusy(null);
    }
  }

  async function save(
    step: Extract<UploadStep, { step: "plugin" }>
  ): Promise<void> {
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
        setState({
          ...step,
          name: taken,
          takenNames: [...step.takenNames, taken],
        });
        return;
      }
      setError(
        failure(caught instanceof Error ? caught : null, t("saveFailed"))
      );
    } finally {
      setBusy(null);
    }
  }

  const bundle = state.bundle;
  const disabled = busy !== null || preparing;
  const nameBlocked =
    state.step === "plugin" &&
    state.takenNames.length > 0 &&
    !canUseName(state.name, state.takenNames);

  return (
    <>
      <Modal.Header
        icon={SvgUploadCloud}
        title={t("title")}
        description={t("description")}
        onClose={disabled ? undefined : onClose}
      />
      <Modal.Body>
        <SkillBundlePicker
          value={bundle}
          compact={state.step !== "pick"}
          disabled={disabled}
          allowPlugin
          busyLabel={busy === "read" ? t("reading") : undefined}
          onPreparingChange={setPreparing}
          onChange={(next) => {
            if (mounted.current) void read(next, false);
          }}
          onError={(message) => {
            setState({ step: "pick", bundle: null });
            setError(message);
          }}
        />
        {state.step === "pick" && (
          <Section gap={1} alignItems="stretch" height="auto">
            <Text as="p" font="main-ui-body" color="text-02">
              {t("requirements.title")}
            </Text>
            <Text as="p" font="secondary-body" color="text-03">
              {t("requirements.skills")}
            </Text>
            <Text as="p" font="secondary-body" color="text-03">
              {t("requirements.mcp")}
            </Text>
            <Text as="p" font="secondary-body" color="text-03">
              {t("requirements.other")}
            </Text>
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
            preview={state.preview}
            saveAsNew={state.saveAsNew}
            name={state.name}
            takenNames={state.takenNames}
            busy={disabled}
            onSaveAsNewChange={(saveAsNew) => {
              setState({ ...state, saveAsNew });
              void read(state.bundle, saveAsNew);
            }}
            onNameChange={(name) => setState({ ...state, name })}
          />
        )}
        {error && (
          <Section role="alert" height="auto" alignItems="start">
            <Text as="p" font="secondary-body" color="status-error-05">
              {error}
            </Text>
          </Section>
        )}
      </Modal.Body>
      <Modal.Footer>
        <Button prominence="secondary" disabled={disabled} onClick={onClose}>
          {t("cancel")}
        </Button>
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
      </Modal.Footer>
    </>
  );
}

export default function UploadPluginModal({
  open,
  pluginId,
  onClose,
  onContinueSkill,
  onSaved,
}: UploadPluginModalProps) {
  const [busy, setBusy] = useState(false);
  return (
    <Modal open={open} onOpenChange={(isOpen) => !isOpen && !busy && onClose()}>
      <Modal.Content width="md" maxHeight="85dvh">
        {open && (
          <UploadPluginModalContent
            pluginId={pluginId}
            onClose={onClose}
            onContinueSkill={onContinueSkill}
            onSaved={onSaved}
            onBusyChange={setBusy}
          />
        )}
      </Modal.Content>
    </Modal>
  );
}
