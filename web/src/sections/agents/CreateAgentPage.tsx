"use client";

import { useRef } from "react";
import { useTranslations } from "next-intl";
import { Form, Formik } from "formik";
import { mutate } from "swr";
import { Button } from "@opal/components";
import { toast } from "@opal/layouts";
import { useNavigation } from "@opal/navigation";
import { useRefreshAgentLists } from "@/lib/agents/hooks";
import { createAgent, parseErrorDetail } from "@/lib/agents/svc";
import type { Agent } from "@/lib/agents/types";
import { usePanel } from "@/lib/customize/hooks";
import { agentPageHref } from "@/lib/customize/paths";
import { SWR_KEYS } from "@/lib/swr-keys";
import { draftKey } from "@/hooks/useDraft";
import {
  AgentDraftManager,
  DescriptionField,
  InstructionsField,
  NameField,
} from "@/sections/agents/editor/AgentFields";
import {
  agentFormValues,
  useAgentFormSchema,
  type AgentFormValues,
} from "@/sections/agents/editor/agentForm";
import { CreatePage } from "@/sections/customize/CustomizePanel";
import {
  customizeListPath,
  useListCrumb,
} from "@/sections/customize/useListCrumb";

/** A new agent: its name, description and instructions. Create opens the
 * agent's page, where its tabs set the rest, as a new skill's page does. */
export default function CreateAgentPage() {
  const t = useTranslations("agents");
  const navigation = useNavigation();
  const panel = usePanel();
  const crumb = useListCrumb("agents");
  const listPath = customizeListPath("agents", panel);
  const refreshAgents = useRefreshAgentLists();
  const schema = useAgentFormSchema();
  const clearDraftRef = useRef<(() => void) | null>(null);

  async function create(values: AgentFormValues): Promise<void> {
    let response: Response;
    try {
      response = await createAgent({
        name: values.name,
        description: values.description,
        system_prompt: values.instructions,
        replace_base_system_prompt: false,
        task_prompt: "",
        datetime_aware: false,
        allow_delegation: false,
        document_set_ids: [],
        is_public: false,
        users: [],
        groups: [],
        starter_messages: null,
        tool_ids: [],
        integrations: [],
        search_start_date: null,
        uploaded_image_id: null,
        icon_name: null,
        label_ids: null,
        user_file_ids: [],
      });
    } catch (error) {
      toast.error(t("editor.toasts.genericError", { error: String(error) }));
      return;
    }
    if (!response.ok) {
      const detail = await parseErrorDetail(
        response,
        t("editor.toasts.unknownDetail")
      );
      toast.error(t("editor.toasts.createFailed", { detail }));
      return;
    }
    const agent: Omit<Agent, "user_permission"> = await response.json();
    // clear() and not a plain delete, so a pending debounced write stops too.
    clearDraftRef.current?.();
    toast.success(t("editor.toasts.created", { name: agent.name }));
    // A new agent is on for its creator.
    await Promise.all([refreshAgents(), mutate(SWR_KEYS.agentStates)]);
    navigation.go(agentPageHref(agent.id, panel), { replace: true });
  }

  return (
    <Formik
      initialValues={agentFormValues(undefined, {})}
      validationSchema={schema}
      onSubmit={create}
      validateOnMount
    >
      {({ isSubmitting, isValid }) => (
        <Form
          aria-label={t("editor.page.ariaLabel")}
          data-testid="AgentsEditorPage/container"
        >
          <AgentDraftManager
            storageKey={draftKey("agent-editor", "new")}
            clearRef={clearDraftRef}
          />
          <CreatePage
            trail={[crumb]}
            parts={{
              title: t("editor.header.createTitle"),
              description: t("page.create.description"),
              body: (
                <>
                  <NameField />
                  <DescriptionField />
                  <InstructionsField />
                </>
              ),
              footer: (
                <>
                  <Button
                    prominence="secondary"
                    {...navigation.linkTo(listPath)}
                  >
                    {t("page.edit.cancel")}
                  </Button>
                  <Button type="submit" disabled={isSubmitting || !isValid}>
                    {t("editor.header.create.label")}
                  </Button>
                </>
              ),
            }}
          />
        </Form>
      )}
    </Formik>
  );
}
