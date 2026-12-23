"use client";

import { useRef } from "react";
import { useTranslations } from "next-intl";
import { Form, Formik } from "formik";
import { mutate } from "swr";
import { Button } from "@opal/components";
import { SvgRefreshCw } from "@opal/icons";
import { toast } from "@opal/layouts";
import { useNavigation } from "@opal/navigation";
import { useRefreshAgentLists } from "@/lib/agents/hooks";
import {
  createAgent,
  parseErrorDetail,
  updateAgentShares,
} from "@/lib/agents/svc";
import { useTierAtLeast } from "@/lib/tiers/hooks";
import { Tier } from "@/lib/tiers/types";
import type { Agent } from "@/lib/agents/types";
import { usePanel } from "@/lib/customize/hooks";
import { agentPageHref } from "@/lib/customize/paths";
import { useSettings } from "@/lib/settings/hooks";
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
  createRequest,
  invalidOverrides,
  useAgentFormSchema,
  useBuiltInTools,
  type AgentFormValues,
} from "@/sections/agents/editor/agentForm";
import { CreatePage } from "@/sections/customize/CustomizePanel";
import {
  customizeListPath,
  useListCrumb,
} from "@/sections/customize/useListCrumb";

/** A new agent: its name, description and instructions. Create opens the
 * agent's page, where its tabs set the rest, as a new skill's page does. A
 * restored draft of the editor before the tabs keeps its other fields. */
export default function CreateAgentPage() {
  const t = useTranslations("agents");
  const navigation = useNavigation();
  const panel = usePanel();
  const crumb = useListCrumb("agents");
  const listPath = customizeListPath("agents", panel);
  const refreshAgents = useRefreshAgentLists();
  const schema = useAgentFormSchema("create");
  const { tools, isLoading: toolsLoading } = useBuiltInTools();
  const { vectorDbEnabled } = useSettings();
  const clearDraftRef = useRef<(() => void) | null>(null);
  const enterpriseTier = useTierAtLeast(Tier.ENTERPRISE);

  async function create(values: AgentFormValues): Promise<void> {
    let response: Response;
    try {
      response = await createAgent(
        createRequest(values, tools, vectorDbEnabled)
      );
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
    // A restored draft can hold share levels, which the create request
    // cannot carry; they apply now, as the editor before the tabs did.
    const draft = values.shared_draft;
    if (draft) {
      const payload = {
        user_shares: draft.userShares.map((share) => ({
          user_id: share.user.id,
          permission: share.permission,
        })),
        group_shares: draft.groupShares.map((share) => ({
          group_id: share.group_id,
          permission: share.permission,
        })),
        is_public: draft.isPublic,
        public_permission: draft.publicPermission,
      };
      // A failed share keeps its levels in a toast that stays, with Retry,
      // also after the agent's page opens; the draft goes with the create.
      const toastId = `agent-share-${agent.id}`;
      const share = async (): Promise<void> => {
        const shareError = await updateAgentShares(
          agent.id,
          payload,
          enterpriseTier
        );
        if (!shareError) {
          toast.dismiss(toastId);
          return;
        }
        toast.error(t("editor.toasts.sharingFailed", { error: shareError }), {
          id: toastId,
          duration: Infinity,
          action: {
            icon: SvgRefreshCw,
            label: t("page.create.retryShare"),
            showLabel: true,
            onClick: () => void share(),
          },
        });
      };
      await share();
    }
    // The toast stays, so the user can copy the values it lists.
    const leftOut = invalidOverrides(values);
    if (leftOut.length > 0)
      toast.warning(t("page.create.overridesLeftOut"), {
        description: leftOut.join("\n"),
        duration: Infinity,
      });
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
                  <Button
                    type="submit"
                    disabled={isSubmitting || !isValid || toolsLoading}
                  >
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
