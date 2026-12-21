"use client";

import { useReturnPath } from "@/lib/scheduledTasks/hooks";
import { useTranslations } from "next-intl";
import { Button, Card, Modal, Text, TextButton } from "@opal/components";
import { SvgUnPlugged } from "@opal/illustrations";
import { IllustrationContent } from "@opal/layouts";
import { richNodes } from "@opal/utils";
import { customizeTabHref } from "@/lib/customize/paths";
import { connectStep } from "@/lib/integrations/connect";
import { useMemberIntegrations } from "@/lib/integrations/hooks";
import type { MemberIntegration } from "@/lib/integrations/types";
import { integrationLogo } from "@/sections/integrations/integrationLogo";
import { useIntegrationStateCopy } from "@/sections/integrations/integrationLabels";
import MemberReasonText from "@/sections/integrations/MemberReasonText";
import IntegrationConnectButton from "@/sections/plugins/IntegrationConnectButton";
import PluginModalContent from "@/sections/plugins/PluginModalContent";
import ActionPoliciesLoadError from "@/sections/scheduledTasks/ActionPoliciesLoadError";
import { IntegrationLine } from "@/sections/scheduledTasks/TaskIntegrationRow";

interface TaskConnectIntegrationsModalProps {
  /** The integrations the task list shows already. */
  listedIds: ReadonlySet<number>;
  /** An integration is ready: the task list should show it, turned on. */
  onReady: (integrationId: number) => void;
  /** Called before a blocked sign-in tab moves the sign-in to this page. */
  onRedirect?: (integrationId: number) => boolean | void;
  onClose: () => void;
}

/** Connect an integration without leaving the task form. */
export default function TaskConnectIntegrationsModal({
  listedIds,
  onReady,
  onRedirect,
  onClose,
}: TaskConnectIntegrationsModalProps) {
  const t = useTranslations("scheduledTasks.connectIntegrations");
  const tIntegrations = useTranslations("customize.integrations");
  const members = useMemberIntegrations();
  // Only the rows that Connect can fix are candidates.
  const candidates = (members.data ?? []).filter(
    (integration) =>
      !listedIds.has(integration.id) &&
      integration.access.state === "not_connected" &&
      connectStep(integration) !== null
  );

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
        <Modal.Body alignItems="stretch">
          {members.isLoading ? (
            <Text as="p" font="secondary-body" color="text-03">
              {t("loading")}
            </Text>
          ) : members.error && !members.data ? (
            <ActionPoliciesLoadError
              retry={() => void members.mutate()}
              message={tIntegrations("loadFailed")}
            />
          ) : candidates.length === 0 ? (
            <IllustrationContent
              size="sm"
              illustration={SvgUnPlugged}
              title={t("empty")}
            />
          ) : (
            <Card
              padding={1}
              rounding={4}
              border="solid"
              color="background-tint-01"
            >
              {candidates.map((integration) => (
                <CandidateRow
                  key={integration.id}
                  integration={integration}
                  onReady={onReady}
                  onRedirect={onRedirect}
                />
              ))}
            </Card>
          )}
        </Modal.Body>
        <Modal.Footer>
          <TextButton
            font="secondary-action"
            href={customizeTabHref("integrations")}
            target="_blank"
          >
            {t("browse")}
          </TextButton>
          <Button prominence="secondary" onClick={onClose}>
            {t("done")}
          </Button>
        </Modal.Footer>
      </PluginModalContent>
    </Modal>
  );
}

interface CandidateRowProps {
  integration: MemberIntegration;
  onReady: (integrationId: number) => void;
  onRedirect?: (integrationId: number) => boolean | void;
  /** Replaces the line that says what Connect does. */
  status?: string;
}

/** An integration that Connect can turn on or sign in to. */
export function CandidateRow({
  integration,
  onReady,
  onRedirect,
  status,
}: CandidateRowProps) {
  const t = useTranslations("scheduledTasks.connectIntegrations");
  const returnPath = useReturnPath();
  const stateCopy = useIntegrationStateCopy();

  return (
    <IntegrationLine
      icon={integrationLogo(integration)}
      name={integration.name}
      fullStatus={status !== undefined}
      status={
        status ??
        (connectStep(integration) === "turn_on"
          ? t("state.off")
          : stateCopy.memberReason(integration.access) === null
            ? t("state.signIn")
            : richNodes(<MemberReasonText access={integration.access} />))
      }
    >
      <IntegrationConnectButton
        integration={integration}
        returnPath={returnPath}
        hideReason
        onConnected={() => onReady(integration.id)}
        onRedirect={onRedirect && (() => onRedirect(integration.id))}
      />
    </IntegrationLine>
  );
}
