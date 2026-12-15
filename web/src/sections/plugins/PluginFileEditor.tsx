"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import {
  Button,
  InputTextArea,
  InputTypeIn,
  LineItemButton,
  Text,
} from "@opal/components";
import { InputVertical, Section, SplitCard } from "@opal/layouts";
import { SvgFileText, SvgPlus, SvgTrash } from "@opal/icons";
import {
  COMMAND_SKILLS_DIR,
  editorManifest,
  manifestField,
  withManifestField,
} from "@/lib/plugins/upload";
import type { BundleEditorFile } from "@/lib/skills/bundleUpload";

type PathError = "invalid" | "duplicate" | "reserved";

/** Why a typed path cannot be a file of the plugin, or null when it can. */
function pathError(
  path: string,
  files: readonly BundleEditorFile[]
): PathError | null {
  const parts = path.split("/");
  if (
    path.includes("\\") ||
    parts.some((part) => part === "" || part === "." || part === "..")
  )
    return "invalid";
  if (parts[0] === COMMAND_SKILLS_DIR) return "reserved";
  return files.some((file) => file.path === path) ? "duplicate" : null;
}

const MANIFEST_FIELDS = ["name", "description"] as const;

interface PluginFileEditorProps {
  files: readonly BundleEditorFile[];
  onChange: (files: BundleEditorFile[]) => void;
  disabled: boolean;
  /** A new version keeps the name of its plugin. */
  lockName?: boolean;
}

/** The files of a plugin as text: a list of paths beside the selected file,
 * with the name and description of its plugin.json as fields above. */
export default function PluginFileEditor({
  files,
  onChange,
  disabled,
  lockName = false,
}: PluginFileEditorProps) {
  const t = useTranslations("plugins.editor");
  const contentsCopy = useTranslations("customize.skillPage.contents");
  const [selected, setSelected] = useState<string | null>(null);
  const [newPath, setNewPath] = useState("");
  const [addError, setAddError] = useState<PathError | null>(null);
  const shown =
    files.find((file) => file.path === selected) ?? files[0] ?? null;
  const manifest = editorManifest(files);

  function setText(path: string, text: string) {
    onChange(files.map((file) => (file.path === path ? { path, text } : file)));
  }

  function addFile() {
    const path = newPath.trim().replace(/^\/+/, "");
    const error = pathError(path, files);
    setAddError(error);
    if (error) return;
    onChange(
      [...files, { path, text: "" }].sort((left, right) =>
        left.path.localeCompare(right.path)
      )
    );
    setSelected(path);
    setNewPath("");
  }

  const inputVariant = disabled ? "disabled" : "primary";
  return (
    <Section gap={3} alignItems="stretch" height="auto">
      {manifest === null ? (
        <Text as="p" font="secondary-body" color="text-03">
          {t("noManifest")}
        </Text>
      ) : (
        MANIFEST_FIELDS.map((field) => {
          const value = manifestField(manifest.text, field);
          return (
            <InputVertical key={field} withLabel title={t(`fields.${field}`)}>
              <InputTypeIn
                aria-label={t(`fields.${field}`)}
                value={value ?? ""}
                // A plugin.json that is not a JSON object has no fields to write.
                variant={
                  value === null || (lockName && field === "name")
                    ? "disabled"
                    : inputVariant
                }
                onChange={(event) => {
                  const text = withManifestField(
                    manifest.text,
                    field,
                    event.target.value
                  );
                  if (text !== null) setText(manifest.path, text);
                }}
              />
            </InputVertical>
          );
        })
      )}
      {manifest !== null && manifestField(manifest.text, "name") === null && (
        <Text as="p" font="secondary-body" color="status-warning-05">
          {t("manifestInvalid")}
        </Text>
      )}
      <SplitCard
        minHeight={32}
        resizable
        resizeLabel={t("resizeFiles")}
        aside={
          <>
            <Section
              role="list"
              aria-label={t("files")}
              gap={0.25}
              alignItems="stretch"
              height="auto"
            >
              {files.map((file) => (
                <Section
                  key={file.path}
                  role="listitem"
                  alignItems="stretch"
                  height="auto"
                >
                  <LineItemButton
                    icon={SvgFileText}
                    title={file.path}
                    titleMaxLines={1}
                    state={file.path === shown?.path ? "selected" : "empty"}
                    selectVariant="select-heavy"
                    onClick={() => setSelected(file.path)}
                  />
                </Section>
              ))}
            </Section>
          </>
        }
      >
        {shown === null ? (
          <Text as="p" font="secondary-body" color="text-03">
            {t("empty")}
          </Text>
        ) : (
          <>
            <Section
              flexDirection="row"
              justifyContent="between"
              alignItems="center"
              height="auto"
              gap={1}
            >
              <Text as="p" font="secondary-mono" color="text-03" maxLines={1}>
                {`/${shown.path}`}
              </Text>
              <Button
                prominence="tertiary"
                icon={SvgTrash}
                disabled={disabled}
                aria-label={contentsCopy("removeFile", { name: shown.path })}
                tooltip={contentsCopy("removeFile", { name: shown.path })}
                onClick={() =>
                  onChange(files.filter((file) => file.path !== shown.path))
                }
              />
            </Section>
            {"text" in shown ? (
              <InputTextArea
                aria-label={t("fileText", { path: shown.path })}
                mono
                rows={18}
                value={shown.text}
                variant={disabled ? "disabled" : "internal"}
                onChange={(event) => setText(shown.path, event.target.value)}
              />
            ) : (
              <Text as="p" font="secondary-body" color="text-03">
                {t("notText")}
              </Text>
            )}
          </>
        )}
      </SplitCard>
      <Section flexDirection="row" alignItems="center" gap={1} height="auto">
        <InputTypeIn
          aria-label={t("addFile.path")}
          placeholder={t("addFile.placeholder")}
          value={newPath}
          variant={inputVariant}
          onChange={(event) => {
            setNewPath(event.target.value);
            setAddError(null);
          }}
          onKeyDown={(event) => {
            if (event.key === "Enter") addFile();
          }}
        />
        <Button
          prominence="secondary"
          icon={SvgPlus}
          disabled={disabled || newPath.trim() === ""}
          onClick={addFile}
        >
          {t("addFile.button")}
        </Button>
      </Section>
      {addError && (
        <Section role="alert" height="auto" alignItems="start">
          <Text as="p" font="secondary-body" color="status-error-05">
            {t(`addFile.errors.${addError}`)}
          </Text>
        </Section>
      )}
    </Section>
  );
}
