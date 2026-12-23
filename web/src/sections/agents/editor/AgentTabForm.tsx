"use client";

import { useEffect, useState, type ReactNode } from "react";
import { useTranslations } from "next-intl";
import { Form, Formik, useFormikContext } from "formik";
import { Button } from "@opal/components";
import { SvgEdit } from "@opal/icons";
import { Section, toast } from "@opal/layouts";
import { patchAgent } from "@/lib/agents/svc";
import type { FullAgent } from "@/lib/agents/types";
import type { AgentEditableTab } from "@/lib/customize/paths";
import { useSettings } from "@/lib/settings/hooks";
import {
  agentFormValues,
  tabPatch,
  useAgentFormSchema,
  type AgentFormValues,
  type BuiltInTools,
} from "@/sections/agents/editor/agentForm";
import {
  FormWarningsEffect,
  useFileStatus,
} from "@/sections/agents/editor/AgentFields";

/** Tells the page whether the form has unsaved changes. */
function DirtyReporter({ onChange }: { onChange: (dirty: boolean) => void }) {
  const { dirty } = useFormikContext<AgentFormValues>();
  useEffect(() => {
    onChange(dirty);
  }, [dirty, onChange]);
  useEffect(() => () => onChange(false), [onChange]);
  return null;
}

function SaveButtons({
  onCancel,
  saving,
}: {
  onCancel: () => void;
  saving: boolean;
}) {
  const t = useTranslations("agents.page.edit");
  const { dirty, isValid, values } = useFormikContext<AgentFormValues>();
  const { uploading } = useFileStatus(values.user_file_ids);
  return (
    <>
      <Button prominence="secondary" disabled={saving} onClick={onCancel}>
        {t("cancel")}
      </Button>
      <Button
        type="submit"
        disabled={!dirty || !isValid || saving || uploading}
        tooltip={uploading ? t("uploading") : undefined}
      >
        {saving ? t("saving") : t("save")}
      </Button>
    </>
  );
}

export interface AgentTabFormProps {
  agent: FullAgent;
  tab: AgentEditableTab;
  /** The tab's label, the accessible name of its form. */
  label: string;
  tools: BuiltInTools;
  /** The user can change the agent. */
  canEdit: boolean;
  editing: boolean;
  onEditingChange: (editing: boolean) => void;
  /** Tells the page whether there are unsaved changes, for its leave guard. */
  onDirtyChange: (dirty: boolean) => void;
  /** Runs `leave` now, or after the user confirms losing unsaved changes. */
  confirmLeave: (leave: () => void) => void;
  /** Reloads the agent after a save. */
  onSaved: () => Promise<void>;
  /** The tab as a reader sees it. */
  view: ReactNode;
  /** The tab's fields, in a form of the agent's values. */
  fields: ReactNode;
}

/**
 * One tab of an agent's page. Edit changes the tab in place, as a skill's
 * Contents tab does, and Save sends only this tab's changed fields, so a save
 * never clears a field of another tab.
 */
export default function AgentTabForm({
  agent,
  tab,
  label,
  tools,
  canEdit,
  editing,
  onEditingChange,
  onDirtyChange,
  confirmLeave,
  onSaved,
  view,
  fields,
}: AgentTabFormProps) {
  const t = useTranslations("agents.page.edit");
  const { vectorDbEnabled } = useSettings();
  const schema = useAgentFormSchema();
  const [saving, setSaving] = useState(false);
  const initial = agentFormValues(agent, tools);

  async function save(values: AgentFormValues): Promise<void> {
    const patch = tabPatch(tab, values, initial, tools, vectorDbEnabled);
    if (Object.keys(patch).length === 0) {
      onEditingChange(false);
      return;
    }
    setSaving(true);
    try {
      await patchAgent(agent.id, patch);
    } catch (error) {
      toast.error(
        t("failed", {
          detail: error instanceof Error ? error.message : String(error),
        })
      );
      setSaving(false);
      return;
    }
    await onSaved();
    setSaving(false);
    // The form closes, so its unsaved state goes with it.
    onDirtyChange(false);
    onEditingChange(false);
    toast.success(t("saved"));
  }

  if (!editing)
    return (
      <Section gap={1} alignItems="stretch" height="auto">
        {canEdit && (
          <Section
            flexDirection="row"
            justifyContent="end"
            height="auto"
            gap={0.5}
          >
            <Button
              prominence="secondary"
              icon={SvgEdit}
              aria-label={t("editTab", { tab: label })}
              onClick={() => onEditingChange(true)}
            >
              {t("edit")}
            </Button>
          </Section>
        )}
        {view}
      </Section>
    );

  return (
    <Formik
      initialValues={initial}
      validationSchema={schema}
      onSubmit={save}
      validateOnMount
      initialStatus={{ warnings: {} }}
    >
      <Form aria-label={label}>
        <FormWarningsEffect />
        <DirtyReporter onChange={onDirtyChange} />
        <Section gap={1} alignItems="stretch" height="auto">
          <Section
            flexDirection="row"
            justifyContent="end"
            height="auto"
            gap={0.5}
          >
            <SaveButtons
              saving={saving}
              onCancel={() => confirmLeave(() => onEditingChange(false))}
            />
          </Section>
          <Section gap={2} alignItems="stretch" height="auto">
            {fields}
          </Section>
        </Section>
      </Form>
    </Formik>
  );
}
