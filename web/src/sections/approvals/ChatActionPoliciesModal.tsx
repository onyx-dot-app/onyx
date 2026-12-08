"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { Button, Modal, Text } from "@opal/components";
import { SvgRevert } from "@opal/icons";
import { Section } from "@opal/layouts";
import { IconLoader } from "@opal/loaders";
import { useChatActionPolicies } from "@/lib/integrations/hooks";
import type {
  ChatActionPolicyView,
  PolicyValue,
} from "@/lib/integrations/types";
import { POLICY_ORDER } from "@/lib/integrations/utils";
import type { ChatActionPolicy } from "@/lib/tools/types";
import PolicyToggle from "@/sections/actions/PolicyToggle";
import PluginModalContent from "@/sections/plugins/PluginModalContent";

function pickKey(integrationId: number, action: string): string {
  return JSON.stringify([integrationId, action]);
}

interface ChatActionPoliciesModalProps {
  chatSessionId: string;
  /** The chat's picks when the modal opens. */
  picks: readonly ChatActionPolicy[];
  onClose: () => void;
  /** The picks to keep; the chat then runs in the custom mode. */
  onSave: (picks: ChatActionPolicy[]) => void;
}

/**
 * The policy of each action in one chat. The picks stage here and apply on
 * Save. A pick equal to the action's default is not kept, so the action
 * follows its default again.
 */
export default function ChatActionPoliciesModal({
  chatSessionId,
  picks: initialPicks,
  onClose,
  onSave,
}: ChatActionPoliciesModalProps) {
  const t = useTranslations("chat.input.approvalMode.modal");
  const { data, error, isLoading, mutate } =
    useChatActionPolicies(chatSessionId);
  const [picks, setPicks] = useState(
    () =>
      new Map(
        initialPicks.map((pick) => [
          pickKey(pick.integration_id, pick.action),
          pick,
        ])
      )
  );

  function setPick(
    integrationId: number,
    view: ChatActionPolicyView,
    policy: PolicyValue | null
  ) {
    setPicks((current) => {
      const next = new Map(current);
      const key = pickKey(integrationId, view.key);
      if (policy === null || policy === view.policy) next.delete(key);
      else
        next.set(key, {
          integration_id: integrationId,
          action: view.key,
          policy,
        });
      return next;
    });
  }

  return (
    <Modal
      open
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
    >
      <PluginModalContent>
        <Modal.Header
          title={t("title")}
          description={t("description")}
          onClose={onClose}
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
            <Section height="auto" alignItems="stretch" gap={4}>
              {data.integrations.map((integration) => (
                <Section
                  key={integration.integration_id}
                  height="auto"
                  alignItems="stretch"
                  gap={2}
                >
                  <Text as="p" font="main-ui-action" color="text-04">
                    {integration.name}
                  </Text>
                  {integration.actions.map((view) => {
                    const picked =
                      picks.get(pickKey(integration.integration_id, view.key))
                        ?.policy ?? null;
                    // A pick that the lock or the agent does not allow shows
                    // the default; it stays marked so the user can reset it.
                    const value =
                      picked !== null && view.choices.includes(picked)
                        ? picked
                        : view.policy;
                    return (
                      <Section
                        key={view.key}
                        flexDirection="row"
                        justifyContent="between"
                        alignItems="center"
                        height="auto"
                        gap={2}
                      >
                        <Section
                          alignItems="start"
                          height="auto"
                          gap={0}
                          grow={1}
                          basis={0}
                        >
                          <Text
                            font="main-ui-body"
                            color="text-04"
                            wordWrap="wrap-anywhere"
                          >
                            {view.display_name}
                          </Text>
                          {view.description &&
                            view.description !== view.display_name && (
                              <Text
                                font="secondary-body"
                                color="text-03"
                                maxLines={2}
                                overflowTooltip
                              >
                                {view.description}
                              </Text>
                            )}
                          {view.approved_for_chat && (
                            <Text font="secondary-body" color="text-03">
                              {t("approvedForChat")}
                            </Text>
                          )}
                        </Section>
                        {picked !== null && (
                          <Button
                            size="sm"
                            prominence="tertiary"
                            icon={SvgRevert}
                            tooltip={t("reset.label")}
                            aria-label={t("reset.ariaLabel", {
                              name: view.display_name,
                            })}
                            onClick={() =>
                              setPick(integration.integration_id, view, null)
                            }
                          />
                        )}
                        <PolicyToggle
                          label={t("choice", { name: view.display_name })}
                          value={value}
                          disabledValues={POLICY_ORDER.filter(
                            (policy) =>
                              policy !== value && !view.choices.includes(policy)
                          )}
                          onChange={(policy) =>
                            setPick(integration.integration_id, view, policy)
                          }
                        />
                      </Section>
                    );
                  })}
                </Section>
              ))}
            </Section>
          )}
        </Modal.Body>
        <Modal.Footer>
          <Button prominence="secondary" onClick={onClose}>
            {t("cancel")}
          </Button>
          <Button disabled={!data} onClick={() => onSave([...picks.values()])}>
            {t("save")}
          </Button>
        </Modal.Footer>
      </PluginModalContent>
    </Modal>
  );
}
