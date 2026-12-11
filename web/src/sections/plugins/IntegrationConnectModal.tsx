"use client";

import type { ComponentProps } from "react";
import { useTranslations } from "next-intl";
import { Button, Card, Modal, Text } from "@opal/components";
import { ContentAction, Section } from "@opal/layouts";
import { richNodes } from "@opal/utils";
import { SvgCheckCircle, SvgKey, SvgPlug } from "@opal/icons";
import type { MemberIntegration } from "@/lib/integrations/types";
import IntegrationConnectButton from "@/sections/plugins/IntegrationConnectButton";
import { useIntegrationStateCopy } from "@/sections/integrations/integrationLabels";

interface IntegrationConnectModalProps {
  integrations: readonly MemberIntegration[];
  /** Where an OAuth callback returns when no waiting tab closes it. */
  returnPath: string;
  onClose: () => void;
  onCloseAutoFocus?: ComponentProps<typeof Modal.Content>["onCloseAutoFocus"];
}

export default function IntegrationConnectModal({
  integrations,
  returnPath,
  onClose,
  onCloseAutoFocus,
}: IntegrationConnectModalProps) {
  const t = useTranslations("plugins.chat.connectPrompt");
  const stateCopy = useIntegrationStateCopy();
  return (
    <Modal open onOpenChange={(open) => !open && onClose()}>
      <Modal.Content
        width="sm"
        preventAccidentalClose={false}
        onCloseAutoFocus={onCloseAutoFocus}
      >
        <Modal.Header
          icon={SvgKey}
          title={t("title")}
          description={t("description")}
          onClose={onClose}
        />
        <Modal.Body padding={4} gap={3} alignItems="stretch">
          <Section gap={2} alignItems="stretch" height="auto">
            {integrations.map((integration) => {
              const { access } = integration;
              const connected = access.state === "connected";
              const reason = stateCopy.memberReason(access);
              const reasonColor = stateCopy.memberReasonColor(access.reason);
              return (
                <Card key={integration.id} padding={3} border="solid">
                  <ContentAction
                    icon={connected ? SvgCheckCircle : SvgPlug}
                    color={connected ? "success" : "default"}
                    title={integration.name}
                    description={
                      reason === null
                        ? stateCopy.memberLabel(access.state)
                        : reasonColor === "text-03"
                          ? reason
                          : richNodes(<Text color={reasonColor}>{reason}</Text>)
                    }
                    padding={0}
                    rightChildren={
                      <IntegrationConnectButton
                        integration={integration}
                        returnPath={returnPath}
                        hideReason
                      />
                    }
                  />
                </Card>
              );
            })}
          </Section>
          <Text font="secondary-body" color="text-03">
            {t("hint")}
          </Text>
        </Modal.Body>
        <Modal.Footer>
          <Button prominence="secondary" onClick={onClose}>
            {t("done.label")}
          </Button>
        </Modal.Footer>
      </Modal.Content>
    </Modal>
  );
}
