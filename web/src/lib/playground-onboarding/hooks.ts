"use client";

import { useEffect, useState } from "react";
import { useTranslations } from "next-intl";
import useSWR from "swr";
import { useSearchParams } from "@opal/navigation";
import { useAgents } from "@/lib/agents/hooks";
import { NEW_AGENT_DRAFT_KEY } from "@/lib/agents/newAgentDraft";
import { readDraft } from "@/hooks/useDraft";
import { errorHandlingFetcher, skipRetryOnAuthError } from "@/lib/fetcher";
import { hasPermission } from "@/lib/permissions/utils";
import {
  GUIDED_AGENT_BACK_FROM_SET,
  GUIDED_AGENT_BACK_PARAM,
  GUIDED_AGENT_PARAM,
  guidedAgentTemplates,
  guidedAgentUseCase,
  type GuidedAgentTemplate,
} from "@/lib/playground-onboarding/agentTemplates";
import { updateOnboarding } from "@/lib/playground-onboarding/svc";
import type {
  GuidedAgentEditing,
  PlaygroundOnboarding,
  UseCase,
} from "@/lib/playground-onboarding/types";
import { useSettings } from "@/lib/settings/hooks";
import { SWR_KEYS } from "@/lib/swr-keys";
import { Permission } from "@/lib/types";
import { useUser } from "@/providers/UserProvider";

/** The workspace's onboarding. Only admins on the playground ask; null when the
 * workspace has none, such as one made before onboarding existed. */
export function usePlaygroundOnboarding() {
  const { is_playground } = useSettings();
  const { isAdmin } = useUser();
  const { data, mutate, isLoading } = useSWR<PlaygroundOnboarding | null>(
    is_playground && isAdmin ? SWR_KEYS.playgroundOnboarding : null,
    errorHandlingFetcher,
    {
      // Saves write their response into the cache, so a later visit to /app
      // needs no refetch. Focus refetches, so another tab's answers show up.
      revalidateIfStale: false,
      revalidateOnReconnect: false,
      onErrorRetry: skipRetryOnAuthError,
    }
  );
  return { record: data, mutate, isLoading };
}

/** Whether the guided agent picker opens for this person: the playground
 * creator, after onboarding, while the workspace has no agent of its own and
 * they have not asked to stop seeing it. `close` hides it until the next
 * visit, or for good with `dontShowAgain`. */
export function useGuidedAgentPicker() {
  const { user, permissions } = useUser();
  const { record, mutate } = usePlaygroundOnboarding();
  const { agents, isLoading: agentsLoading, error: agentsError } = useAgents();
  const [closed, setClosed] = useState(false);

  const open =
    !closed &&
    !!record &&
    record.owner_user_id === user?.id &&
    record.step === "done" &&
    !record.agent_picker_dismissed &&
    hasPermission(permissions, Permission.ADD_AGENTS) &&
    !agentsLoading &&
    !agentsError &&
    !agents.some((agent) => !agent.builtin_persona);

  async function close(dontShowAgain: boolean): Promise<void> {
    setClosed(true);
    if (!dontShowAgain) return;
    const saved = await updateOnboarding({ agent_picker_dismissed: true });
    await mutate(saved, { revalidate: false });
  }

  return { open, useCase: record?.use_case ?? null, close };
}

/** The template the agent editor was filled from, when the playground
 * creator opened it from the guided agent picker; null for everyone else and
 * for an existing agent; undefined while that is not known yet. */
export function useGuidedAgentEditor(
  isNewAgent: boolean
): GuidedAgentEditing | null | undefined {
  const t = useTranslations("onboarding.playground.guidedAgent");
  const searchParams = useSearchParams();
  const { user } = useUser();
  const { record, isLoading } = usePlaygroundOnboarding();
  // Guided only when the editor opened on a saved draft. After a create the
  // draft is gone, so Back to this URL shows the plain editor.
  const [openedOnDraft, setOpenedOnDraft] = useState<boolean | null>(null);
  useEffect(() => {
    setOpenedOnDraft(readDraft(NEW_AGENT_DRAFT_KEY) !== null);
  }, []);

  const templateId = searchParams.get(GUIDED_AGENT_PARAM);
  if (!isNewAgent || !templateId) return null;
  // A failed request falls back to the plain editor.
  if (record === undefined) return isLoading ? undefined : null;
  if (openedOnDraft === null) return undefined;
  if (!openedOnDraft || !record) return null;
  if (record.owner_user_id !== user?.id) return null;
  const useCase = guidedAgentUseCase(record.use_case);
  const template = guidedAgentTemplates(useCase, t).find(
    (candidate) => candidate.id === templateId
  );
  if (!template) return null;
  return {
    template,
    useCase,
    backFromDocumentSet:
      searchParams.get(GUIDED_AGENT_BACK_PARAM) === GUIDED_AGENT_BACK_FROM_SET,
  };
}
