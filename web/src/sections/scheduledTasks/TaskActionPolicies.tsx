"use client";

import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import useSWR from "swr";
import { useTranslations } from "next-intl";
import { Button, Text, useCreateModal } from "@opal/components";
import { Section } from "@opal/layouts";
import { SvgPlus } from "@opal/icons";
import { usePathname, useSearchParams } from "@opal/navigation";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { useMemberIntegrations } from "@/lib/integrations/hooks";
import type { MemberIntegration } from "@/lib/integrations/types";
import type {
  TaskActionSettings,
  TaskIntegrationLink,
  TaskIntegrationView,
} from "@/lib/scheduledTasks/taskTypes";
import { locationKey } from "@/app/app/services/submitLocation";
import styles from "@/sections/plugins/PluginsPage.module.css";
import IntegrationConnectButton from "@/sections/plugins/IntegrationConnectButton";
import IntegrationConnectModal from "@/sections/plugins/IntegrationConnectModal";
import TaskIntegrationCard from "@/sections/scheduledTasks/TaskIntegrationCard";
import TaskAppActionsModal from "@/sections/scheduledTasks/TaskAppActionsModal";
import ActionPoliciesLoadError from "@/sections/scheduledTasks/ActionPoliciesLoadError";

const INHERIT_ALL: TaskActionSettings = { default: "inherit", actions: {} };

/** The integrations of a form that a sign-in redirect left. */
export interface RestoredIntegrations {
  links: TaskIntegrationLink[];
  /** The integration whose sign-in left the page. */
  connectingId: number | null;
}

/** The user has an account for the integration, maybe one to sign in to
 * again. */
function hasAccount(integration: TaskIntegrationView): boolean {
  return (
    integration.status.state === "connected" ||
    integration.status.state === "needs_reconnect"
  );
}

function linkOf(integration: TaskIntegrationView): TaskIntegrationLink {
  return {
    integration_id: integration.id,
    action_settings: integration.action_settings ?? INHERIT_ALL,
  };
}

/** `links`, with the integration `id` turned on when it now has an account. */
function withConnected(
  links: TaskIntegrationLink[],
  catalog: TaskIntegrationView[],
  id: number | null
): TaskIntegrationLink[] {
  const integration = catalog.find((item) => item.id === id);
  if (
    !integration ||
    !hasAccount(integration) ||
    links.some((link) => link.integration_id === integration.id)
  )
    return links;
  return [...links, linkOf(integration)];
}

interface TaskActionPoliciesProps {
  taskId: string | null;
  value: TaskIntegrationLink[] | null;
  onChange: (value: TaskIntegrationLink[]) => void;
  /** The task's integrations, or the catalog for a new task. */
  url: string;
  /** Replaces the starting value after a sign-in redirect. */
  restored?: RestoredIntegrations | null;
  /** Called before a blocked popup moves a sign-in to this tab. */
  onRedirect?: (integrationId: number) => void;
}

/** The integrations a task can use. Only those the user has an account for
 * show, and those the task already links; Connect an integration signs in
 * to the others without leaving the form. */
export default function TaskActionPolicies({
  taskId,
  value,
  onChange,
  url,
  restored = null,
  onRedirect,
}: TaskActionPoliciesProps) {
  const t = useTranslations("actionPolicies");
  const openingId = useId();
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const { data: members } = useMemberIntegrations();
  const [catalog, setCatalog] = useState<TaskIntegrationView[] | null>(null);
  // The integrations the saved task linked as it loaded. They show even
  // without an account, since runs use them once the user connects.
  const [linkedIds, setLinkedIds] = useState<ReadonlySet<number>>(new Set());
  // The integrations the connect modal lists, fixed as it opens so a row
  // that connects stays and shows it.
  const [connectIds, setConnectIds] = useState<number[] | null>(null);
  // A sign-in finishes after renders the modal did not see.
  const valueRef = useRef(value);
  useEffect(() => {
    valueRef.current = value;
  }, [value]);
  const { error, mutate } = useSWR<TaskIntegrationView[], Error>(
    [url, openingId],
    ([url]: [string, string]) => errorHandlingFetcher(url),
    {
      revalidateOnFocus: false,
      revalidateOnMount: true,
      onSuccess: (data) => {
        if (catalog !== null) return;
        setCatalog(data);
        setLinkedIds(
          new Set(
            taskId
              ? data.filter((item) => item.enabled).map((item) => item.id)
              : []
          )
        );
        onChange(
          restored
            ? withConnected(restored.links, data, restored.connectingId)
            : data
                .filter(
                  (item) =>
                    item.enabled && (taskId !== null || hasAccount(item))
                )
                .map(linkOf)
        );
      },
    }
  );
  if (!catalog && error)
    return <ActionPoliciesLoadError retry={() => void mutate()} />;

  async function connected(integrationId: number) {
    const fresh = await mutate();
    if (!fresh) return;
    setCatalog(fresh);
    onChange(withConnected(valueRef.current ?? [], fresh, integrationId));
  }

  const returnPath = locationKey(pathname, searchParams.toString());
  const shown = catalog?.filter(
    (item) => hasAccount(item) || linkedIds.has(item.id)
  );
  const memberById = new Map(members?.map((item) => [item.id, item]));
  const connectable = (catalog ?? []).filter(
    (item) =>
      item.runnable &&
      !hasAccount(item) &&
      !linkedIds.has(item.id) &&
      memberById.has(item.id)
  );
  const connectList = (connectIds ?? []).flatMap((id) => {
    const member = memberById.get(id);
    return member ? [member] : [];
  });
  return (
    <Section height="auto" alignItems="stretch" gap={3}>
      <Text font="main-content-emphasis">{t("taskAppsTitle")}</Text>
      <Text font="secondary-body" color="text-03">
        {t(taskId ? "taskDescription" : "newTaskIntegrationsDescription")}
      </Text>
      <IntegrationGrid
        integrations={shown ?? null}
        empty={catalog?.length ? t("noConnectedIntegrations") : undefined}
        value={value ?? []}
        onChange={onChange}
        connectButton={(integration) => {
          const member = memberById.get(integration.id);
          if (!member || integration.status.state === "connected") return null;
          return (
            <IntegrationConnectButton
              integration={member}
              returnPath={returnPath}
              onConnected={() => void connected(integration.id)}
              onRedirect={onRedirect && (() => onRedirect(integration.id))}
            />
          );
        }}
      />
      {connectable.length > 0 && (
        <Section flexDirection="row" justifyContent="start" height="auto">
          <Button
            prominence="secondary"
            icon={SvgPlus}
            onClick={() => setConnectIds(connectable.map((item) => item.id))}
          >
            {t("connectIntegration.label")}
          </Button>
        </Section>
      )}
      {connectIds && (
        <IntegrationConnectModal
          integrations={connectList}
          returnPath={returnPath}
          description={t("connectIntegration.description")}
          hint={t("connectIntegration.hint")}
          onClose={() => setConnectIds(null)}
          onConnected={(id) => void connected(id)}
          onRedirect={onRedirect}
        />
      )}
    </Section>
  );
}

interface IntegrationGridProps {
  integrations: TaskIntegrationView[] | null;
  /** Shown when no integration shows. @default emptyIntegrations */
  empty?: string;
  value: TaskIntegrationLink[];
  onChange: (value: TaskIntegrationLink[]) => void;
  /** The sign-in button of an integration that is not connected. */
  connectButton: (integration: TaskIntegrationView) => ReactNode;
}
function IntegrationGrid({
  integrations,
  empty,
  value,
  onChange,
  connectButton,
}: IntegrationGridProps) {
  const t = useTranslations("actionPolicies");
  const [editingId, setEditingId] = useState<number | null>(null);
  // The settings of an integration the user turned off, so turning it on
  // again restores them.
  const [turnedOff, setTurnedOff] = useState<
    Record<number, TaskActionSettings>
  >({});
  const actionsModal = useCreateModal();
  if (!integrations) return <Text font="secondary-body">{t("loading")}</Text>;
  if (integrations.length === 0)
    return <Text font="secondary-body">{empty ?? t("emptyIntegrations")}</Text>;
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
      <div className={styles.grid}>
        {integrations.map((integration) => {
          const link = linkFor(integration.id);
          return (
            <TaskIntegrationCard
              key={integration.id}
              integration={integration}
              enabled={link !== undefined}
              settings={link?.action_settings ?? INHERIT_ALL}
              connectButton={connectButton(integration)}
              onEdit={() => {
                setEditingId(integration.id);
                actionsModal.toggle(true);
              }}
              onToggle={(enabled) => {
                if (enabled) {
                  save(
                    integration.id,
                    link?.action_settings ??
                      turnedOff[integration.id] ??
                      INHERIT_ALL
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
      </div>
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
              save(editing.id, settings);
              actionsModal.toggle(false);
            }}
          />
        )}
      </actionsModal.Provider>
    </>
  );
}
