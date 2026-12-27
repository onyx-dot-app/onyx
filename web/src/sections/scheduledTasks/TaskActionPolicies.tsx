"use client";

import { useId, useRef, useState } from "react";
import useSWR, { mutate as swrMutate } from "swr";
import { useTranslations } from "next-intl";
import { Button, LinkButton, Text, useCreateModal } from "@opal/components";
import { richNodes } from "@opal/utils";
import { SvgUnPlugged } from "@opal/illustrations";
import { IllustrationContent, Section, toast } from "@opal/layouts";
import { SvgPlug } from "@opal/icons";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { connectStep } from "@/lib/integrations/connect";
import { useMemberIntegrations } from "@/lib/integrations/hooks";
import type { MemberIntegration } from "@/lib/integrations/types";
import {
  isTemplateIntegration,
  type TemplateIntegration,
} from "@/lib/scheduledTasks/templates";
import type {
  TaskActionSettings,
  TaskIntegrationLink,
  TaskIntegrationProblem,
  TaskIntegrationView,
} from "@/lib/scheduledTasks/taskTypes";
import { INHERIT_ALL } from "@/lib/scheduledTasks/utils";
import { removeDeletedIntegration } from "@/lib/scheduledTasks/svc";
import { SWR_KEYS } from "@/lib/swr-keys";
import DetailSection from "@/sections/customize/DetailSection";
import TaskIntegrationRow, {
  IntegrationLine,
} from "@/sections/scheduledTasks/TaskIntegrationRow";
import TaskAppActionsModal from "@/sections/scheduledTasks/TaskAppActionsModal";
import ActionPoliciesLoadError from "@/sections/scheduledTasks/ActionPoliciesLoadError";
import TaskConnectIntegrationsModal, {
  CandidateRow,
} from "@/sections/scheduledTasks/TaskConnectIntegrationsModal";
import { useIntegrationProblemText } from "@/lib/scheduledTasks/hooks";

/** The integrations of a form that a sign-in redirect left. */

/** The settings without actions that the integration no longer has. An
 * unavailable action is still the integration's, so its setting stays. */
function fitSettings(
  settings: TaskActionSettings,
  integration: TaskIntegrationView
): TaskActionSettings {
  const ids = new Set(integration.actions.map((action) => action.id));
  return {
    ...settings,
    actions: Object.fromEntries(
      Object.entries(settings.actions).filter(([id]) => ids.has(Number(id)))
    ),
  };
}

export interface RestoredIntegrations {
  /** Null: the list had not loaded, so the task's links start as usual. */
  links: TaskIntegrationLink[] | null;
  /** The integration whose sign-in left the page; null for links that a
   * copied task starts with. */
  connectingId: number | null;
  /** The links of the task that the form copies. */
  copied?: TaskIntegrationLink[];
}

interface TaskActionPoliciesProps {
  taskId: string | null;
  value: TaskIntegrationLink[] | null;
  onChange: (value: TaskIntegrationLink[]) => void;
  /** Called when the user changes the list, not on a background update. */
  onEdit?: () => void;
  /** The task's integrations, or the catalog for a new task. */
  url: string;
  /** The task's integrations that a run cannot use; those without a row in
   * the list (no access, removed) show as their own rows. */
  problems?: readonly TaskIntegrationProblem[];
  /** Replaces the starting value after a sign-in redirect, or with the
   * links of a copied task. */
  restored?: RestoredIntegrations | null;
  /** Called before a blocked sign-in tab moves a sign-in to this page. */
  onRedirect?: (integrationId: number) => boolean | void;
  /** The integration that the task's template uses. */
  suggested?: TemplateIntegration;
}

export default function TaskActionPolicies({
  taskId,
  value,
  onChange,
  onEdit,
  url,
  problems = [],
  restored = null,
  onRedirect,
  suggested,
}: TaskActionPoliciesProps) {
  const t = useTranslations("actionPolicies");
  const openingId = useId();
  const [seeded, setSeeded] = useState(false);
  // The modal's ready handler; null while the modal is closed.
  const [connectReady, setConnectReady] = useState<
    ((integrationId: number) => void) | null
  >(null);
  // How often the user turned each integration on or off for the task.
  const toggles = useRef(new Map<number, number>());
  // Integrations made ready from the connect modal; the next list turns
  // them on for the task.
  const readied = useRef(new Set<number>());
  // Links a refetch dropped because their integration left the list; they
  // come back with their settings if it returns before a save.
  const pruned = useRef(new Map<number, TaskIntegrationLink>());
  // Refetched on focus, so an integration that the user connects in
  // Customize in another tab shows here.
  const { data, error, mutate } = useSWR<TaskIntegrationView[], Error>(
    [url, openingId],
    ([url]: [string, string]) => errorHandlingFetcher(url),
    {
      revalidateOnMount: true,
      onSuccess: (catalog) => {
        const listed = new Map(
          catalog.map((integration) => [integration.id, integration])
        );
        // Settings kept from before the refetch drop actions that the
        // integration no longer has, as the server would refuse them.
        function fit(link: TaskIntegrationLink): TaskIntegrationLink {
          const integration = listed.get(link.integration_id);
          return integration
            ? {
                ...link,
                action_settings: fitSettings(link.action_settings, integration),
              }
            : link;
        }
        function linkOf(integration: TaskIntegrationView): TaskIntegrationLink {
          return {
            integration_id: integration.id,
            action_settings: integration.action_settings ?? INHERIT_ALL,
          };
        }
        if (seeded) {
          // A save must not send an integration that left the list.
          const current = value ?? [];
          const stillListed = current.filter((link) =>
            listed.has(link.integration_id)
          );
          const kept = stillListed.map(fit);
          const trimmed = kept.some(
            (link, index) =>
              Object.keys(link.action_settings.actions).length !==
              Object.keys(stillListed[index]?.action_settings.actions ?? {})
                .length
          );
          for (const link of current)
            if (!listed.has(link.integration_id))
              pruned.current.set(link.integration_id, link);
          const returned = [...pruned.current.values()]
            .filter(
              (link) =>
                listed.has(link.integration_id) &&
                !kept.some(
                  (item) => item.integration_id === link.integration_id
                )
            )
            .map(fit);
          for (const link of returned)
            pruned.current.delete(link.integration_id);
          kept.push(...returned);
          const reconnected = returned.some((link) =>
            readied.current.has(link.integration_id)
          );
          // A readied integration already on the task is done; turning it
          // off later must not add it back.
          for (const link of kept) readied.current.delete(link.integration_id);
          const added = catalog
            .filter((integration) => readied.current.has(integration.id))
            .map(linkOf);
          for (const link of added) readied.current.delete(link.integration_id);
          // The user asked for these integrations, so their arrival is an edit.
          if (added.length > 0 || reconnected) onEdit?.();
          if (
            kept.length !== current.length ||
            trimmed ||
            returned.length > 0 ||
            added.length > 0
          )
            onChange([...kept, ...added]);
          return;
        }
        setSeeded(true);
        // A link whose integration is not in the list, such as one whose
        // connection expired, comes back with its settings if the user
        // connects it before a save.
        for (const link of [
          ...(restored?.copied ?? []),
          ...(restored?.links ?? []),
        ])
          if (!listed.has(link.integration_id))
            pruned.current.set(link.integration_id, link);
        const defaults = catalog
          .filter((integration) => integration.enabled)
          .map(linkOf);
        // The list can change during the sign-in, so the restored links
        // keep only integrations that it still has.
        const links =
          !restored || restored.links === null
            ? defaults
            : restored.links
                .filter((link) => listed.has(link.integration_id))
                .map(fit);
        // Integrations turned on while the list loaded, and the one that the
        // sign-in connected, join the task. A failed sign-in adds nothing.
        const added = catalog.filter(
          (integration) =>
            !links.some((link) => link.integration_id === integration.id) &&
            (readied.current.has(integration.id) ||
              (integration.id === restored?.connectingId &&
                integration.status.state === "connected"))
        );
        for (const integration of catalog)
          readied.current.delete(integration.id);
        const joined = added.map((integration) => {
          const held =
            pruned.current.get(integration.id) ??
            restored?.copied?.find(
              (link) => link.integration_id === integration.id
            );
          pruned.current.delete(integration.id);
          return held ? fit(held) : linkOf(integration);
        });
        onChange([...links, ...joined]);
      },
    }
  );
  /** Turns an integration on for the task once a connect makes it ready. A
   * turn-on that ends after the user turned the integration on or off for
   * the task must not undo that choice. */
  function readyHandler(): (integrationId: number) => void {
    const seen = new Map(toggles.current);
    return (integrationId) => {
      if (
        (toggles.current.get(integrationId) ?? 0) ===
        (seen.get(integrationId) ?? 0)
      )
        readied.current.add(integrationId);
      void mutate();
    };
  }
  return (
    <DetailSection title={t("taskAppsTitle")}>
      <Section height="auto" alignItems="stretch" gap={1}>
        <Text as="p" font="main-content-emphasis">
          {t("taskAppsTitle")}
        </Text>
        <Text as="p" font="secondary-body" color="text-03">
          {t(taskId ? "taskDescription" : "newTaskIntegrationsDescription")}
        </Text>
      </Section>
      {!data && error ? (
        <ActionPoliciesLoadError retry={() => void mutate()} />
      ) : (
        <>
          <IntegrationList
            integrations={data ?? null}
            value={value ?? []}
            onChange={(next) => {
              const before = (value ?? []).map((link) => link.integration_id);
              const after = next.map((link) => link.integration_id);
              for (const id of [...before, ...after])
                if (before.includes(id) !== after.includes(id)) {
                  toggles.current.set(id, (toggles.current.get(id) ?? 0) + 1);
                  // The user's choice replaces a turn-on still waiting for a list.
                  readied.current.delete(id);
                }
              onEdit?.();
              onChange(next);
            }}
            onConnected={() => {
              // The user asked for this connect, so it counts as an edit.
              onEdit?.();
              void mutate();
            }}
            onRedirect={onRedirect}
            suggested={suggested}
            readyHandler={readyHandler}
            taskId={taskId}
            unavailable={problems.filter(
              (problem) =>
                problem.kind === "no_access" || problem.kind === "removed"
            )}
          />
          <Text as="p" font="secondary-body" color="text-03">
            {richNodes(
              <>
                {t("moreIntegrations.prompt")}{" "}
                <LinkButton
                  external={false}
                  onClick={() => {
                    const ready = readyHandler();
                    setConnectReady(() => ready);
                  }}
                >
                  {t("moreIntegrations.link")}
                </LinkButton>
              </>
            )}
          </Text>
        </>
      )}
      {connectReady && (
        <TaskConnectIntegrationsModal
          listedIds={new Set((data ?? []).map((integration) => integration.id))}
          onReady={connectReady}
          onRedirect={onRedirect}
          onClose={() => setConnectReady(null)}
        />
      )}
    </DetailSection>
  );
}

type Suggestion =
  | { kind: "connect"; candidate: MemberIntegration }
  | { kind: "unavailable" }
  | { kind: "loading" }
  | { kind: "failed"; retry: () => void };

/** The template's integration when the task list does not show it: one it
 * can connect, or none that the user can use. */
function suggestionOf(
  suggested: TemplateIntegration | undefined,
  integrations: readonly TaskIntegrationView[],
  members: ReturnType<typeof useMemberIntegrations>
): Suggestion | null {
  if (!suggested) return null;
  if (members.error && !members.data)
    return { kind: "failed", retry: () => void members.mutate() };
  if (!members.data) return { kind: "loading" };
  const matches = members.data.filter((integration) =>
    isTemplateIntegration(integration, suggested)
  );
  if (
    matches.some((match) =>
      integrations.some((integration) => integration.id === match.id)
    )
  )
    return null;
  const candidate = matches.find(
    (integration) =>
      integration.access.state === "not_connected" &&
      connectStep(integration) !== null
  );
  return candidate ? { kind: "connect", candidate } : { kind: "unavailable" };
}

interface SuggestedRowProps {
  suggested: TemplateIntegration;
  candidate: MemberIntegration;
  readyHandler: () => (integrationId: number) => void;
  onRedirect?: (integrationId: number) => boolean | void;
}

/** The template's integration as a row of the list, with Connect. */
function SuggestedRow({
  suggested,
  candidate,
  readyHandler,
  onRedirect,
}: SuggestedRowProps) {
  const t = useTranslations("scheduledTasks.suggestedIntegration");
  // A connect can end after a focus refresh put the integration in the list
  // and the user turned it on or off, so the handler keeps the switch counts
  // from when the row showed, as the modal does from when it opened. The
  // row mounts again each time it shows.
  const [onReady] = useState(readyHandler);
  return (
    <CandidateRow
      integration={candidate}
      status={t("connect", { name: suggested.name })}
      onReady={onReady}
      onRedirect={onRedirect}
    />
  );
}

interface IntegrationListProps {
  integrations: TaskIntegrationView[] | null;
  value: TaskIntegrationLink[];
  onChange: (value: TaskIntegrationLink[]) => void;
  onConnected: () => void;
  onRedirect?: (integrationId: number) => boolean | void;
  /** The integration that the task's template uses. */
  suggested?: TemplateIntegration;
  readyHandler: () => (integrationId: number) => void;
  taskId: string | null;
  unavailable: TaskIntegrationProblem[];
}
function IntegrationList({
  integrations,
  value,
  onChange,
  onConnected,
  onRedirect,
  suggested,
  readyHandler,
  taskId,
  unavailable,
}: IntegrationListProps) {
  const t = useTranslations("actionPolicies");
  const tSuggested = useTranslations("scheduledTasks.suggestedIntegration");
  const tIntegrations = useTranslations("customize.integrations");
  const members = useMemberIntegrations();
  const suggestion = suggestionOf(suggested, integrations ?? [], members);
  const [editingId, setEditingId] = useState<number | null>(null);
  // The settings of an integration the user turned off, so turning it on
  // again restores them.
  const [turnedOff, setTurnedOff] = useState<
    Record<number, TaskActionSettings>
  >({});
  const actionsModal = useCreateModal();
  if (!integrations || suggestion?.kind === "loading")
    return (
      <Text as="p" font="secondary-body" color="text-03">
        {t("loading")}
      </Text>
    );
  if (suggestion?.kind === "failed" && integrations.length === 0)
    return (
      <ActionPoliciesLoadError
        retry={suggestion.retry}
        message={tIntegrations("loadFailed")}
      />
    );
  if (integrations.length === 0 && unavailable.length === 0 && !suggestion)
    return (
      <IllustrationContent
        size="sm"
        illustration={SvgUnPlugged}
        title={t("emptyIntegrations")}
      />
    );
  const linkFor = (integrationId: number) =>
    value.find((link) => link.integration_id === integrationId);
  const editing = integrations.find(
    (integration) => integration.id === editingId
  );
  function save(integrationId: number, settings: TaskActionSettings) {
    onChange([
      ...value.filter((link) => link.integration_id !== integrationId),
      { integration_id: integrationId, action_settings: settings },
    ]);
  }
  return (
    <>
      {suggestion?.kind === "failed" && (
        <ActionPoliciesLoadError
          retry={suggestion.retry}
          message={tIntegrations("loadFailed")}
        />
      )}
      <Section height="auto" alignItems="stretch" gap={0}>
        {suggested && suggestion?.kind === "connect" && (
          <SuggestedRow
            suggested={suggested}
            candidate={suggestion.candidate}
            readyHandler={readyHandler}
            onRedirect={onRedirect}
          />
        )}
        {suggested && suggestion?.kind === "unavailable" && (
          <IntegrationLine
            icon={SvgPlug}
            name={suggested.name}
            status={tSuggested("unavailable", { name: suggested.name })}
            warning
            fullStatus
          />
        )}
        {integrations.map((integration) => {
          const link = linkFor(integration.id);
          return (
            <TaskIntegrationRow
              key={integration.id}
              integration={integration}
              member={members.data?.find((item) => item.id === integration.id)}
              onRetryMember={
                members.error && !members.data
                  ? () => void members.mutate()
                  : undefined
              }
              enabled={link !== undefined}
              settings={link?.action_settings ?? INHERIT_ALL}
              onConnected={onConnected}
              onRedirect={onRedirect && (() => onRedirect(integration.id))}
              onEdit={() => {
                setEditingId(integration.id);
                actionsModal.toggle(true);
              }}
              onToggle={(enabled) => {
                if (enabled) {
                  save(
                    integration.id,
                    fitSettings(
                      link?.action_settings ??
                        turnedOff[integration.id] ??
                        INHERIT_ALL,
                      integration
                    )
                  );
                  return;
                }
                if (link)
                  setTurnedOff((prev) => ({
                    ...prev,
                    [integration.id]: link.action_settings,
                  }));
                onChange(
                  value.filter((item) => item.integration_id !== integration.id)
                );
              }}
            />
          );
        })}
        {unavailable.map((problem) => (
          <UnavailableRow
            key={`${problem.kind}-${problem.removed_id ?? problem.integration_id}`}
            problem={problem}
            taskId={taskId}
          />
        ))}
      </Section>
      <actionsModal.Provider>
        {editing && (
          <TaskAppActionsModal
            key={editing.id}
            integration={editing}
            settings={
              linkFor(editing.id)?.action_settings ??
              turnedOff[editing.id] ??
              INHERIT_ALL
            }
            onClose={() => actionsModal.toggle(false)}
            onSave={(settings) => {
              // An action can leave the integration while the modal is open.
              save(editing.id, fitSettings(settings, editing));
              actionsModal.toggle(false);
            }}
          />
        )}
      </actionsModal.Provider>
    </>
  );
}

interface UnavailableRowProps {
  problem: TaskIntegrationProblem;
  taskId: string | null;
}

/** An integration the task linked that it cannot use: no access, or deleted
 * by an admin. A deleted one stays until the owner removes it. */
function UnavailableRow({ problem, taskId }: UnavailableRowProps) {
  const t = useTranslations("scheduledTasks.integrationProblems");
  const problemText = useIntegrationProblemText();
  const [busy, setBusy] = useState(false);
  const removable =
    problem.kind === "removed" && problem.removed_id != null && taskId !== null;

  async function remove() {
    if (!taskId || problem.removed_id == null) return;
    setBusy(true);
    try {
      const saved = await removeDeletedIntegration(taskId, problem.removed_id);
      await Promise.all([
        swrMutate(SWR_KEYS.chatScheduledTask(taskId), saved, {
          revalidate: false,
        }),
        swrMutate(SWR_KEYS.chatScheduledTasks),
      ]);
    } catch (error) {
      toast.error(error instanceof Error ? error.message : t("removeFailed"));
      setBusy(false);
    }
  }

  return (
    <IntegrationLine
      icon={SvgPlug}
      name={problem.name}
      status={problemText(problem)}
      warning
    >
      {removable && (
        <Button
          size="md"
          prominence="secondary"
          disabled={busy}
          aria-label={t("removeLabel", { name: problem.name })}
          onClick={() => void remove()}
        >
          {t("removeFromTask")}
        </Button>
      )}
    </IntegrationLine>
  );
}
