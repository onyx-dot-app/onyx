"use client";

import {
  useEffect,
  useRef,
  useState,
  type ReactNode,
  type RefObject,
} from "react";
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
  /** A save runs: the fields cannot change until it ends. */
  saving: boolean;
  /** Files still upload; Save waits for them. */
  uploading: boolean;
  save: () => void;
  /** Goes around Save, which takes focus back after a failed save. */
  saveRef: RefObject<HTMLSpanElement | null>;
  cancel: () => void;
}

export interface AgentEditorProps {
  agent: FullAgent;
  tools: BuiltInTools;
  /** Shows a tab, such as the first tab with an error. */
  showTab: (tab: AgentEditableTab) => void;
  /** Ends edit mode. A save that ends after the session closed does not
   * call it. */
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
    // The values when edit mode opened. A reload of the agent during edit
    // mode does not change them.
    initialValues: initial,
    dirty,
    validateForm,
    setTouched,
  } = useFormikContext<AgentFormValues>();
  const { uploading } = useFileStatus(values.user_file_ids);
  const [saving, setSaving] = useState(false);
  const saveRef = useRef<HTMLSpanElement>(null);
  // A save that ends after its edit session closed, also after the user
  // opened edit mode again or left the page, must not close the new session.
  // Each session mounts its own form.
  const open = useRef(false);
  useEffect(() => {
    open.current = true;
    return () => {
      open.current = false;
    };
  }, []);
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
    // The fields cannot change while the save runs (`AgentDraft.saving`),
    // so the save sends the whole draft, and the next edit session starts
    // from the reloaded agent.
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
      saveRef.current?.querySelector("button")?.focus();
      return;
    }
    const reloaded = await onSaved().catch(() => false);
    toast.success(t("saved"));
    if (!reloaded) toast.warning(t("reloadFailed"));
    if (!open.current) return;
    // Edit mode closes, so its unsaved state goes with it.
    onDirtyChange(false);
    close();
  }

  return (
    <>
      <FormWarningsEffect />
      {children({
        changed: changedTabs(values, initial),
        saving,
        uploading,
        save: () => void save(),
        saveRef,
        cancel: () => confirmLeave(close),
      })}
    </>
  );
}
