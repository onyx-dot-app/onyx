"use client";

import { useState } from "react";
import { useTranslations } from "next-intl";
import { useSWRConfig } from "swr";
import {
  Button,
  Card,
  EmptyMessageCard,
  Modal,
  Text,
  TextButton,
} from "@opal/components";
import { toast } from "@opal/layouts";
import { SvgPlug } from "@opal/icons";
import { customizeTabHref } from "@/lib/customize/paths";
import { needsAdmin } from "@/lib/integrations/connect";
import { useMemberIntegrations } from "@/lib/integrations/hooks";
import { setIntegrationEnabled } from "@/lib/integrations/svc";
import type { MemberIntegration } from "@/lib/integrations/types";
import { SWR_KEYS } from "@/lib/swr-keys";
import { integrationLogo } from "@/sections/integrations/integrationLogo";
import IntegrationConnectButton from "@/sections/plugins/IntegrationConnectButton";
import PluginModalContent from "@/sections/plugins/PluginModalContent";
import ActionPoliciesLoadError from "@/sections/scheduledTasks/ActionPoliciesLoadError";
import { IntegrationLine } from "@/sections/scheduledTasks/TaskIntegrationRow";
import { useReturnPath } from "@/sections/scheduledTasks/useReturnPath";

interface TaskConnectIntegrationsModalProps {
  /** The integrations the task list shows already. */
  listedIds: ReadonlySet<number>;
  /** An integration is ready: the task list should show it, turned on. */
  onReady: (integrationId: number) => void;
  /** Called before a blocked sign-in tab moves the sign-in to this page. */
  onRedirect?: (integrationId: number) => boolean | void;
  onClose: () => void;
}

/** Turn on or connect an integration without leaving the task form. */
export default function TaskConnectIntegrationsModal({
  listedIds,
  onReady,
  onRedirect,
  onClose,
}: TaskConnectIntegrationsModalProps) {
  const t = useTranslations("scheduledTasks.connectIntegrations");
  const tIntegrations = useTranslations("customize.integrations");
  const members = useMemberIntegrations();
  // URL-pattern apps ("custom") have no chat tools, so a task cannot use them.
  const candidates = (members.data ?? []).filter(
    (integration) =>
      !listedIds.has(integration.id) &&
      integration.shape !== "custom" &&
      (integration.access.state === "turn_on" ||
        integration.access.state === "sign_in")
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
        <Modal.Body>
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
            <EmptyMessageCard icon={SvgPlug} title={t("empty")} />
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
}

function CandidateRow({ integration, onReady, onRedirect }: CandidateRowProps) {
  const t = useTranslations("scheduledTasks.connectIntegrations");
  const { mutate } = useSWRConfig();
  const returnPath = useReturnPath();
  const [busy, setBusy] = useState(false);
  const connected = integration.status.state === "connected";

  async function turnOn() {
    setBusy(true);
    try {
      const updated = await setIntegrationEnabled(integration.id, true);
      await mutate(SWR_KEYS.integrations);
      if (updated.status.state === "connected") onReady(integration.id);
    } catch (error) {
      toast.error(
        error instanceof Error && error.message
          ? error.message
          : t("turnOnFailed", { name: integration.name })
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <IntegrationLine
      icon={integrationLogo(integration)}
      name={integration.name}
      status={
        integration.access.state === "turn_on"
          ? t("state.off")
          : // An Onyx sign-in has no button here; the reason says what to do.
            (integration.status.reason ?? t("state.signIn"))
      }
    >
      {integration.access.state === "turn_on" ? (
        <Button
          size="md"
          prominence="secondary"
          disabled={busy}
          aria-label={t("turnOnLabel", { name: integration.name })}
          onClick={() => void turnOn()}
        >
          {t("turnOn")}
        </Button>
      ) : needsAdmin(integration) ? (
        <Text as="p" font="secondary-body" color="text-03">
          {t("askAdmin")}
        </Text>
      ) : connected ? null : (
        <IntegrationConnectButton
          integration={integration}
          returnPath={returnPath}
          onConnected={() => onReady(integration.id)}
          onRedirect={onRedirect && (() => onRedirect(integration.id))}
        />
      )}
    </IntegrationLine>
  );
}
