"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";
import { useTranslations } from "next-intl";
import { Form, Formik, useFormikContext } from "formik";
import { Button } from "@opal/components";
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
  editing: boolean;
  onEditingChange: (editing: boolean) => void;
  /** Tells the page whether there are unsaved changes, for its leave guard. */
  onDirtyChange: (dirty: boolean) => void;
  /** Runs `leave` now, or after the user confirms losing unsaved changes. */
  confirmLeave: (leave: () => void) => void;
  /** Reloads the agent after a save; false when the reload failed. */
  onSaved: () => Promise<boolean>;
  /** The tab as a reader sees it. */
  view: ReactNode;
  /** The tab's fields, in a form of the agent's values. */
  fields: ReactNode;
}

/**
 * One tab of an agent's page. The header's Edit changes the tab in place, as
 * a skill's header Edit does, and Save sends only this tab's changed fields,
 * so a save never clears a field of another tab.
 */
export default function AgentTabForm({
  editing,
  view,
  ...props
}: AgentTabFormProps) {
  if (!editing) return <>{view}</>;
  return <TabEditor {...props} />;
}

function TabEditor({
  agent,
  tab,
  label,
  tools,
  onEditingChange,
  onDirtyChange,
  confirmLeave,
  onSaved,
  fields,
}: Omit<AgentTabFormProps, "editing" | "view">) {
  const t = useTranslations("agents.page.edit");
  const { vectorDbEnabled } = useSettings();
  const schema = useAgentFormSchema(tab);
  const [saving, setSaving] = useState(false);
  // The values when the edit started. A reload of the agent while the form
  // is open does not change them, so a save sends only what the user changed.
  const [initial] = useState(() => agentFormValues(agent, tools));
  // A save that ends after the user left this editor does not close the
  // editor that is open then.
  const open = useRef(true);
  useEffect(() => {
    open.current = true;
    return () => {
      open.current = false;
    };
  }, []);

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
    const reloaded = await onSaved();
    toast.success(t("saved"));
    if (!reloaded) toast.warning(t("reloadFailed"));
    if (!open.current) return;
    setSaving(false);
    // The form closes, so its unsaved state goes with it.
    onDirtyChange(false);
    onEditingChange(false);
  }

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
