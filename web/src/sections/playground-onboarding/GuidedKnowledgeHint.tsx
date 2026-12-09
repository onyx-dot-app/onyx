"use client";

import { useTranslations } from "next-intl";
import { Button, Card, Text } from "@opal/components";
import { SvgExternalLink, SvgFiles, SvgPlug } from "@opal/icons";
import { Content, Section } from "@opal/layouts";
import { useNavigation } from "@opal/navigation";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { withConnectorReturn } from "@/lib/connectors/returnTo";
import {
  guidedAgentEditorReturnHref,
  type GuidedAgentTemplateId,
} from "@/lib/playground-onboarding/agentTemplates";

const NEW_DOCUMENT_SET_PATH = `${ADMIN_ROUTES.DOCUMENT_SETS.path}/new`;

interface GuidedKnowledgeHintProps {
  templateId: GuidedAgentTemplateId;
}

/** Under Knowledge, while nothing is picked: what an agent can answer from,
 * and a way to make a document set that comes back to this editor. */
export default function GuidedKnowledgeHint({
  templateId,
}: GuidedKnowledgeHintProps) {
  const t = useTranslations("onboarding.playground.guidedAgent.knowledge");
  const navigation = useNavigation();
  const newSetPath = withConnectorReturn(
    NEW_DOCUMENT_SET_PATH,
    guidedAgentEditorReturnHref(templateId)
  );

  return (
    <Card rounding={3} padding={3} color="background-tint-01">
      <Section gap={0.5} alignItems="stretch" height="auto">
        <Text as="p" font="main-ui-action" color="text-05">
          {t("title")}
        </Text>
        <Content
          font="secondary-action"
          icon={SvgPlug}
          title={t("sources.title")}
          description={t("sources.description")}
        />
        <Content
          font="secondary-action"
          icon={SvgFiles}
          title={t("sets.title")}
          description={t("sets.description")}
        />
        <Section
          flexDirection="row"
          justifyContent="between"
          alignItems="center"
          height="auto"
        >
          <Text font="secondary-body" color="text-03">
            {t("newSet.question")}
          </Text>
          {newSetPath && (
            <Button
              size="sm"
              prominence="secondary"
              icon={SvgExternalLink}
              {...navigation.linkTo(newSetPath)}
            >
              {t("newSet.label")}
            </Button>
          )}
        </Section>
      </Section>
    </Card>
  );
}
