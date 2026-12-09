"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import {
  Button,
  Card,
  InputChoice,
  InputTypeIn,
  Modal,
  SelectCard,
  Text,
  useModal,
} from "@opal/components";
import { SvgCheckAllCircle, SvgPlug, SvgRevert } from "@opal/icons";
import type { IconFunctionComponent } from "@opal/types";
import { ContentAction, Section } from "@opal/layouts";
import { IconLoader } from "@opal/loaders";
import {
  useChatActionPolicies,
  useMemberIntegrations,
} from "@/lib/integrations/hooks";
import type {
  ChatActionPolicyView,
  ChatIntegrationActionPolicies,
  MemberIntegration,
  PolicyValue,
} from "@/lib/integrations/types";
import type { ChatActionPolicy } from "@/lib/tools/types";
import { usePolicyOptions } from "@/sections/actions/PolicyToggle";
import { integrationLogo } from "@/sections/integrations/integrationLogo";
import PluginModalContent from "@/sections/plugins/PluginModalContent";

function logoOf(
  members: readonly MemberIntegration[] | undefined,
  integrationId: number
): IconFunctionComponent {
  const member = members?.find((item) => item.id === integrationId);
  return member ? integrationLogo(member) : SvgPlug;
}

function pickKey(integrationId: number, action: string): string {
  return JSON.stringify([integrationId, action]);
}

type Picks = ReadonlyMap<string, ChatActionPolicy>;

/**
 * The policy that shows for an action. A pick that the lock or the agent
 * does not allow shows the default; it stays a pick so the user can reset it.
 */
function shownPolicy(
  picks: Picks,
  integrationId: number,
  view: ChatActionPolicyView
): PolicyValue {
  const picked = picks.get(pickKey(integrationId, view.key))?.policy;
  return picked !== undefined && view.choices.includes(picked)
    ? picked
    : view.policy;
}

interface ChatActionPoliciesModalProps {
  /** Null for a chat that does not exist yet. */
  chatSessionId: string | null;
  /** The agent of the chat. */
  agentId: number;
  /** The chat's picks when the modal opens. */
  picks: readonly ChatActionPolicy[];
  /** The picks to keep; the chat then runs in the manual mode. */
  onSave: (picks: ChatActionPolicy[]) => void;
}

/**
 * The policy of each action in one chat. The picks stage here and apply on
 * Apply. A pick equal to the action's default is not kept, so the action
 * follows its default again.
 */
export default function ChatActionPoliciesModal({
  chatSessionId,
  agentId,
  picks: initialPicks,
  onSave,
}: ChatActionPoliciesModalProps) {
  const t = useTranslations("chat.input.approvalMode.modal");
  const modal = useModal();
  const close = () => modal.toggle(false);
  const { data, error, isLoading, mutate } = useChatActionPolicies(
    chatSessionId,
    agentId
  );
  const { data: members } = useMemberIntegrations();
  const [picks, setPicks] = useState<Picks>(
    () =>
      new Map(
        initialPicks.map((pick) => [
          pickKey(pick.integration_id, pick.action),
          pick,
        ])
      )
  );

  // Sets `policy` on each of `views`; null follows the default again.
  function setPolicy(
    integrationId: number,
    views: readonly ChatActionPolicyView[],
    policy: PolicyValue | null
  ) {
    setPicks((current) => {
      const next = new Map(current);
      for (const view of views) {
        const key = pickKey(integrationId, view.key);
        if (policy === null || policy === view.policy) next.delete(key);
        else
          next.set(key, {
            integration_id: integrationId,
            action: view.key,
            policy,
          });
      }
      return next;
    });
  }

  return (
    <Modal open={modal.isOpen} onOpenChange={modal.toggle}>
      <PluginModalContent>
        <Modal.Header
          icon={SvgCheckAllCircle}
          title={t("title")}
          description={t("description")}
          onClose={close}
        />
        <Modal.Body>
          {isLoading ? (
            <IconLoader />
          ) : error || !data ? (
            <Section alignItems="start" gap={2} height="auto">
              <Text as="p" font="secondary-body" color="text-03">
                {t("loadError")}
              </Text>
              <Button prominence="secondary" onClick={() => void mutate()}>
                {t("retry")}
              </Button>
            </Section>
          ) : data.integrations.length === 0 ? (
            <Text as="p" font="secondary-body" color="text-03">
              {t("empty")}
            </Text>
          ) : (
            <Section height="auto" alignItems="stretch" gap={2}>
              {data.integrations.map((integration) => (
                <IntegrationCard
                  key={integration.integration_id}
                  integration={integration}
                  icon={logoOf(members, integration.integration_id)}
                  picks={picks}
                  onPolicy={(views, policy) =>
                    setPolicy(integration.integration_id, views, policy)
                  }
                />
              ))}
            </Section>
          )}
        </Modal.Body>
        <Modal.Footer>
          <Button prominence="secondary" onClick={close}>
            {t("cancel")}
          </Button>
          <Button onClick={() => onSave([...picks.values()])}>
            {t("apply")}
          </Button>
        </Modal.Footer>
      </PluginModalContent>
    </Modal>
  );
}

interface IntegrationCardProps {
  integration: ChatIntegrationActionPolicies;
  icon: IconFunctionComponent;
  picks: Picks;
  onPolicy: (
    views: readonly ChatActionPolicyView[],
    policy: PolicyValue | null
  ) => void;
}

/**
 * One integration: a header with the control that sets each of its actions,
 * and a body with one card for each action.
 */
function IntegrationCard({
  integration,
  icon,
  picks,
  onPolicy,
}: IntegrationCardProps) {
  const t = useTranslations("chat.input.approvalMode.modal");
  const policyOptions = usePolicyOptions();
  const [open, setOpen] = useState(true);
  const [query, setQuery] = useState("");
  const needle = query.trim().toLowerCase();
  const { integration_id: integrationId, actions } = integration;
  const shown = actions.map((view) => shownPolicy(picks, integrationId, view));
  const [first] = shown;
  // The value that each action has, or none when they differ.
  const overall =
    first !== undefined && shown.every((value) => value === first)
      ? first
      : null;

  const matches = actions
    .map((view, index) => ({ view, value: shown[index] ?? view.policy }))
    .filter(({ view }) =>
      [view.display_name, view.key, view.description ?? ""].some((text) =>
        text.toLowerCase().includes(needle)
      )
    );
  const anyPicked = actions.some((view) =>
    picks.has(pickKey(integrationId, view.key))
  );

  return (
    <SelectCard
      expandable
      expanded={open}
      expandableContentHeight="full"
      state="filled"
      padding={2}
      rounding={4}
      onClick={() => setOpen((value) => !value)}
      aria-expanded={open}
      expandedContent={
        <Section height="auto" alignItems="stretch" gap={1} padding={2}>
          {needle !== "" && matches.length === 0 && (
            <Text as="p" font="secondary-body" color="text-03">
              {t("search.empty")}
            </Text>
          )}
          {matches.map(({ view, value }) => {
            const picked = picks.has(pickKey(integrationId, view.key));
            return (
              <Card key={view.key} padding={1} rounding={3} border="solid">
                <ContentAction
                  padding={1}
                  title={view.display_name}
                  description={
                    view.approved_for_chat
                      ? t("approvedForChat")
                      : view.description &&
                          view.description !== view.display_name
                        ? view.description
                        : undefined
                  }
                  rightChildren={
                    <Section
                      flexDirection="row"
                      alignItems="center"
                      width="auto"
                      height="auto"
                      gap={1}
                    >
                      {picked && (
                        <Button
                          size="sm"
                          prominence="tertiary"
                          icon={SvgRevert}
                          tooltip={t("reset.label")}
                          aria-label={t("reset.ariaLabel", {
                            name: view.display_name,
                          })}
                          onClick={() => onPolicy([view], null)}
                        />
                      )}
                      <InputChoice
                        label={t("choice", { name: view.display_name })}
                        size="sm"
                        value={value}
                        options={policyOptions.map((option) => ({
                          ...option,
                          disabled:
                            option.value !== value &&
                            !view.choices.includes(option.value),
                        }))}
                        onValueChange={(policy) => onPolicy([view], policy)}
                      />
                    </Section>
                  }
                />
              </Card>
            );
          })}
        </Section>
      }
    >
      <Section height="auto" alignItems="stretch" gap={1}>
        <ContentAction
          padding={0}
          icon={icon}
          title={integration.name}
          description={integration.description ?? undefined}
          rightChildren={
            // A click or a key on the control must not fold the card.
            <div
              role="presentation"
              onClick={(event) => event.stopPropagation()}
              onKeyDown={(event) => event.stopPropagation()}
            >
              <Section
                flexDirection="row"
                alignItems="center"
                width="auto"
                height="auto"
                gap={1}
              >
                {anyPicked && (
                  <Button
                    size="sm"
                    prominence="tertiary"
                    icon={SvgRevert}
                    tooltip={t("reset.labelAll")}
                    aria-label={t("reset.ariaLabelAll", {
                      name: integration.name,
                    })}
                    onClick={() => onPolicy(actions, null)}
                  />
                )}
                <InputChoice
                  label={t("choiceAll", { name: integration.name })}
                  size="sm"
                  value={overall}
                  options={policyOptions.map((option) => ({
                    ...option,
                    disabled: !actions.some((view) =>
                      view.choices.includes(option.value)
                    ),
                  }))}
                  onValueChange={(policy) =>
                    onPolicy(
                      actions.filter((view) => view.choices.includes(policy)),
                      policy
                    )
                  }
                />
              </Section>
            </div>
          }
        />
        {/* A click or a key in the field must not fold the card. */}
        <div
          role="presentation"
          onClick={(event) => event.stopPropagation()}
          onKeyDown={(event) => event.stopPropagation()}
        >
          <InputTypeIn
            variant="internal"
            icon="search"
            placeholder={t("search.placeholder")}
            aria-label={t("search.placeholder")}
            value={query}
            onChange={(event) => {
              setQuery(event.target.value);
              setOpen(true);
            }}
          />
        </div>
      </Section>
    </SelectCard>
  );
}
