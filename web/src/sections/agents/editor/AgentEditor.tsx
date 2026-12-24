"use client";

import { useEffect, useState, type ReactNode } from "react";
import { useTranslations } from "next-intl";
import { Formik, setNestedObjectValues, useFormikContext } from "formik";
import { toast } from "@opal/layouts";
import { patchAgent } from "@/lib/agents/svc";
import type { FullAgent } from "@/lib/agents/types";
import type { AgentEditableTab } from "@/lib/customize/paths";
import { useSettings } from "@/lib/settings/hooks";
import {
  agentFormValues,
  agentPatch,
  changedTabs,
  firstError,
  useAgentFormSchema,
  type AgentFormValues,
  type BuiltInTools,
} from "@/sections/agents/editor/agentForm";
import {
  FormWarningsEffect,
  useFileStatus,
} from "@/sections/agents/editor/AgentFields";

/** What the page shows of the draft: the tabs with changes, and Save and
 * Cancel for its header. */
export interface AgentDraft {
  /** The tabs whose values differ from the stored agent. */
  changed: Set<AgentEditableTab>;
  saving: boolean;
  /** Files still upload; Save waits for them. */
  uploading: boolean;
  save: () => void;
  cancel: () => void;
}

export interface AgentEditorProps {
  agent: FullAgent;
  tools: BuiltInTools;
  /** Shows a tab, such as the first tab with an error. */
  showTab: (tab: AgentEditableTab) => void;
  /** Ends edit mode, if the user is still on the page; a save can end
   * after the user left it. */
  close: () => void;
  /** Runs `leave` now, or after the user confirms losing unsaved changes. */
  confirmLeave: (leave: () => void) => void;
  /** Tells the page whether there are unsaved changes, for its leave guard. */
  onDirtyChange: (dirty: boolean) => void;
  /** Reloads the agent after a save; false when the reload failed. */
  onSaved: () => Promise<boolean>;
  /** The page, with the draft's Save, Cancel and changed tabs. */
  children: (draft: AgentDraft) => ReactNode;
}

/**
 * Edit mode of an agent's page: one form for every tab, so values, errors,
 * uploads and warnings stay when the user changes tabs. Save sends the fields
 * that changed on all tabs in one request, so they go live together.
 */
export default function AgentEditor(props: AgentEditorProps) {
  const schema = useAgentFormSchema("agent");
  // The values when the edit started. A reload of the agent while the form
  // is open does not change them, so a save sends only what the user changed.
  const [initial] = useState(() => agentFormValues(props.agent, props.tools));
  return (
    <Formik
      initialValues={initial}
      validationSchema={schema}
      // Save validates and sends the request itself (`AgentDraftState`).
      onSubmit={() => undefined}
      validateOnMount
      initialStatus={{ warnings: {} }}
    >
      <AgentDraftState {...props} />
    </Formik>
  );
}

/** Moves focus to the field once its tab shows. */
function focusField(field: string): void {
  // Two frames: the URL changes the tab first, then the tab shows.
  requestAnimationFrame(() =>
    requestAnimationFrame(() => {
      const panel = document.querySelector(
        '[role="tabpanel"][data-state="active"]'
      );
      const target =
        panel?.querySelector<HTMLElement>(`[name="${field}"]`) ??
        panel?.querySelector<HTMLElement>('[aria-invalid="true"]') ??
        null;
      target?.focus();
    })
  );
}

/** The edit session that is open, one at a time, and the number of
 * sessions so far, which gives each its id. */
let openSession: number | null = null;
let sessionCount = 0;

function AgentDraftState({
  agent,
  tools,
  showTab,
  close,
  confirmLeave,
  onDirtyChange,
  onSaved,
  children,
}: AgentEditorProps) {
  const t = useTranslations("agents.page.edit");
  const { vectorDbEnabled } = useSettings();
  const {
    values,
    // The stored values: the values when edit mode opened, then those of the
    // last save. A reload of the agent during edit mode does not change them.
    initialValues: initial,
    dirty,
    validateForm,
    setTouched,
    resetForm,
    setValues,
  } = useFormikContext<AgentFormValues>();
  const { uploading } = useFileStatus(values.user_file_ids);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState<AgentFormValues | null>(null);
  // A save that ends after its edit session closed, also after the user
  // opened edit mode again, must not close the new session.
  const [session] = useState(() => (sessionCount += 1));
  useEffect(() => {
    openSession = session;
    return () => {
      if (openSession === session) openSession = null;
    };
  }, [session]);
  useEffect(() => {
    onDirtyChange(dirty);
  }, [dirty, onDirtyChange]);
  useEffect(() => () => onDirtyChange(false), [onDirtyChange]);

  async function save(): Promise<void> {
    if (saving) return;
    if (uploading) {
      toast.warning(t("uploading"));
      return;
    }
    const errors = await validateForm();
    if (Object.keys(errors).length > 0) {
      // Every error shows, and the user goes to the first one.
      await setTouched(setNestedObjectValues(errors, true), false);
      const first = firstError(errors);
      if (first) {
        showTab(first.tab);
        focusField(first.field);
      } else {
        toast.error(t("invalid"));
      }
      return;
    }
    const patch = agentPatch(values, initial, tools, vectorDbEnabled);
    if (Object.keys(patch).length === 0) {
      close();
      return;
    }
    setSaving(true);
    try {
      await patchAgent(agent.id, patch);
    } catch (error) {
      // Edit mode stays open with the draft, so the user can try again.
      toast.error(
        t("failed", {
          detail: error instanceof Error ? error.message : String(error),
        })
      );
      setSaving(false);
      return;
    }
    const reloaded = await onSaved().catch(() => false);
    toast.success(t("saved"));
    if (!reloaded) toast.warning(t("reloadFailed"));
    if (openSession !== session) return;
    setSaving(false);
    // The values that this save sent; the effect below closes edit mode only
    // when the user changed nothing while it ran.
    setSaved(values);
  }

  useEffect(() => {
    if (saved === null) return;
    setSaved(null);
    if (JSON.stringify(values) !== JSON.stringify(saved)) {
      // The user changed a field while the save ran: edit mode stays, and
      // the saved values become what the next save compares against.
      const later = values;
      resetForm({ values: saved });
      void setValues(later, false);
      return;
    }
    // Edit mode closes, so its unsaved state goes with it.
    onDirtyChange(false);
    close();
  }, [saved, values, onDirtyChange, close, resetForm, setValues]);

  return (
    <>
      <FormWarningsEffect />
      {children({
        changed: changedTabs(values, initial),
        saving,
        uploading,
        save: () => void save(),
        cancel: () => confirmLeave(close),
      })}
    </>
  );
}
