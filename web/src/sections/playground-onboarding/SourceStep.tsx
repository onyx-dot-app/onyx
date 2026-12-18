"use client";

import { Button } from "@opal/components";
import { SvgPlug, SvgZap } from "@opal/icons";
import { Section } from "@opal/layouts";
import { useNavigation } from "@opal/navigation";
import { useTranslations } from "next-intl";
import { useEffect, useRef } from "react";
import useCCPairs from "@/hooks/useCCPairs";
import { useFederatedConnectors } from "@/lib/connectors/hooks";
import { ADMIN_ROUTES } from "@/lib/admin-routes";
import { withConnectorReturn } from "@/lib/connectors/returnTo";
import { capReached } from "@/lib/playground/caps";
import { SOURCE_DESCRIPTION_KEYS } from "@/lib/connectors/constants";
import { ValidSources } from "@/lib/connectors/types/source";
import { getSourceMetadata } from "@/lib/connectors/utils";
import { usePlaygroundCaps } from "@/lib/playground/hooks";
import PlaygroundCapsNotice from "@/lib/playground/PlaygroundCapsNotice";
import { ONBOARDING_PATH } from "@/lib/playground-onboarding/steps";
import type {
  PlaygroundOnboarding,
  UseCase,
} from "@/lib/playground-onboarding/types";
import ChoiceList from "@/sections/playground-onboarding/ChoiceList";
import QuestionHead from "@/sections/playground-onboarding/QuestionHead";

/** The tools offered first for each use case, after the file upload. */
const SOURCES_BY_USE_CASE: Record<UseCase, ValidSources[]> = {
  hr: [ValidSources.GoogleDrive, ValidSources.Sharepoint],
  engineering: [
    ValidSources.Confluence,
    ValidSources.Notion,
    ValidSources.GitHub,
  ],
  support: [ValidSources.Zendesk, ValidSources.Freshdesk, ValidSources.Slack],
  sales: [
    ValidSources.Salesforce,
    ValidSources.Hubspot,
    ValidSources.GoogleDrive,
  ],
  other: [],
};

interface SourceStepProps {
  record: PlaygroundOnboarding;
  disabled: boolean;
  onSkip: () => void;
  /** A connector was added here, such as uploaded files, before the
   * connector list shows it. */
  connectorAdded: boolean;
  /** Opens the file upload, which stays in onboarding. */
  onUpload: () => void;
  /** Moves on once a connector exists, such as one added from the admin
   * pages. */
  onConnectorAdded: () => void;
}

/** Connect the first source: file upload, the tools that fit the use case,
 * or the whole catalog. The admin pages add the connector. */
export default function SourceStep({
  record,
  disabled,
  onSkip,
  connectorAdded,
  onUpload,
  onConnectorAdded,
}: SourceStepProps) {
  const t = useTranslations("onboarding.playground.source");
  const tSources = useTranslations("admin.addConnector");
  const navigation = useNavigation();
  const { caps } = usePlaygroundCaps();
  const { ccPairs, isLoading: loadingPairs } = useCCPairs();
  const { data: federated, isLoading: loadingFederated } =
    useFederatedConnectors();
  const hasConnector =
    connectorAdded || ccPairs.length > 0 || (federated?.length ?? 0) > 0;
  // Skip waits for both lists, so it is never recorded with a connector.
  const connectorsLoading = loadingPairs || loadingFederated;
  // Moves on by itself once, when no other save runs; "Continue" retries.
  const movedOn = useRef(false);
  // oxlint-disable-next-line anti-slop/no-unreasoned-state-sync -- saves the next onboarding step once, when the connector lists load with a connector
  useEffect(() => {
    if (!hasConnector || disabled || movedOn.current) return;
    movedOn.current = true;
    onConnectorAdded();
  }, [hasConnector, disabled, onConnectorAdded]);
  // At the cap the admin pages refuse a new connector, so the rows close too.
  const closed = disabled || capReached(caps.connectors);
  function goBackHereFrom(path: string): void {
    const url = withConnectorReturn(path, ONBOARDING_PATH);
    if (url) navigation.go(url);
  }
  const useCase = record.use_case ?? "other";
  const sources = [ValidSources.File, ...SOURCES_BY_USE_CASE[useCase]];

  return (
    <>
      <QuestionHead
        title={t("title")}
        description={t(`description.${useCase}`)}
      />
      <Section alignItems="stretch" gap={3} height="fit">
        <ChoiceList
          enlargedIcons
          choices={sources.map((source) => {
            const metadata = getSourceMetadata(source);
            return {
              value: source,
              title: metadata.displayName,
              description: tSources(SOURCE_DESCRIPTION_KEYS[source]),
              icon: metadata.icon,
              badge:
                source === ValidSources.File
                  ? {
                      title: t("fastest.label"),
                      color: "success",
                      icon: SvgZap,
                    }
                  : undefined,
            };
          })}
          disabled={closed}
          onPick={(source) =>
            source === ValidSources.File
              ? onUpload()
              : goBackHereFrom(getSourceMetadata(source).adminUrl)
          }
        />
        <Button
          prominence="secondary"
          width="full"
          icon={SvgPlug}
          disabled={disabled}
          onClick={() => goBackHereFrom(ADMIN_ROUTES.CONNECTORS.path)}
        >
          {t("allConnectors.label")}
        </Button>
      </Section>
      <PlaygroundCapsNotice caps={caps} />
      <Section alignItems="center" height="fit">
        {hasConnector ? (
          <Button disabled={disabled} onClick={onConnectorAdded}>
            {t("continue.label")}
          </Button>
        ) : (
          <Button
            prominence="tertiary"
            disabled={disabled || connectorsLoading}
            onClick={onSkip}
          >
            {t("skip.label")}
          </Button>
        )}
      </Section>
    </>
  );
}
