"use client";

import { useEffect } from "react";
import { Button, Text } from "@opal/components";
import { SvgArrowRight, SvgCheckCircle } from "@opal/icons";
import { Content, Section } from "@opal/layouts";
import { TextLoader } from "@opal/loaders";
import { useNavigation } from "@opal/navigation";
import { useTranslations } from "next-intl";
import useCCPairs from "@/hooks/useCCPairs";
import { useVisibilityGatedInterval } from "@/hooks/useVisibilityGatedInterval";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { BlockingScreenTitle } from "@/layouts/BlockingScreen";
import { withConnectorReturn } from "@/lib/connectors/returnTo";
import { ONBOARDING_PATH } from "@/lib/playground-onboarding/steps";

const POLL_MS = 5000;

interface IndexingStepProps {
  disabled: boolean;
  onGoToChat: () => void;
}

/** The first source is indexing: chat works now, and gets better as
 * documents come in. */
export default function IndexingStep({
  disabled,
  onGoToChat,
}: IndexingStepProps) {
  const t = useTranslations("onboarding.playground.indexing");
  const navigation = useNavigation();
  const { ccPairs, refetch } = useCCPairs();
  const indexed = ccPairs.some((pair) => pair.has_successful_run);
  // A federated source is searched at query time, so it has no pair and no
  // run to wait for.
  const waiting = ccPairs.length > 0 && !indexed;

  // The connector list is read once per session, so read it again on arrival
  // (a connector added since may be missing) and until a first run finishes.
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- refetches the connector list from the server once on mount
  useEffect(() => {
    void refetch();
  }, [refetch]);
  useVisibilityGatedInterval(() => void refetch(), waiting ? POLL_MS : null);

  const addAnother = withConnectorReturn(
    ADMIN_ROUTES.CONNECTORS.path,
    ONBOARDING_PATH
  );
  return (
    <>
      <BlockingScreenTitle>
        <Content
          font="heading-headline"
          orientation="stacked"
          headingLevel={1}
          color="success"
          titleColor="text-05"
          icon={SvgCheckCircle}
          title={t("title")}
          description={t("description")}
        />
      </BlockingScreenTitle>
      {indexed && (
        <Text as="p" font="secondary-body" color="text-03">
          {t("done")}
        </Text>
      )}
      {waiting && (
        <TextLoader font="secondary-body">{t("inProgress")}</TextLoader>
      )}
      <Section flexDirection="row" justifyContent="end" gap={2} height="fit">
        <Button
          prominence="secondary"
          disabled={disabled}
          onClick={() => addAnother && navigation.go(addAnother)}
        >
          {t("addAnother.label")}
        </Button>
        <Button
          rightIcon={SvgArrowRight}
          disabled={disabled}
          onClick={onGoToChat}
        >
          {t("goToChat.label")}
        </Button>
      </Section>
    </>
  );
}
