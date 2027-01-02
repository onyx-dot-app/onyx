"use client";

import { Section } from "@opal/layouts";
import {
  SvgDashboard,
  SvgHistory,
  SvgFiles,
  SvgGlobe,
  SvgHardDrive,
  SvgHeadsetMic,
  SvgShareWebhook,
  SvgKey,
  SvgLock,
  SvgPaintBrush,
  SvgOrganization,
  SvgServer,
  SvgShield,
  SvgSliders,
  SvgUserManage,
  SvgUsers,
} from "@opal/icons";
import { useTranslations } from "next-intl";
import "@/app/admin/billing/billing.css";
import type { IconProps } from "@opal/types";
import Card from "@/refresh-components/cards/Card";
import { Button, Text } from "@opal/components";
import { CONTACT_SALES_URL } from "@/lib/constants";

interface PlanFeature {
  icon: React.FunctionComponent<IconProps>;
  text: string;
}

function FeatureColumn({ features }: { features: PlanFeature[] }) {
  return (
    <Section flexDirection="column" alignItems="start" gap={2} height="auto">
      {features.map((feature) => (
        <Section
          key={feature.text}
          flexDirection="row"
          alignItems="start"
          justifyContent="start"
          gap={1}
          width="fit"
          height="auto"
        >
          <div className="plan-card-feature-icon">
            <feature.icon size={16} className="stroke-text-03" />
          </div>
          <Text as="p" font="main-ui-body" color="text-03">
            {feature.text}
          </Text>
        </Section>
      ))}
    </Section>
  );
}

interface PlansViewProps {
  /** A subscription or a license: the workspace is on the plan already. */
  isCurrentPlan?: boolean;
  /** Set when the workspace may pay by card to restore its subscription. */
  onRenew?: () => void;
  hideFeatures?: boolean;
}

export default function PlansView({
  isCurrentPlan,
  onRenew,
  hideFeatures,
}: PlansViewProps) {
  const t = useTranslations("admin.billing");
  const title = t("plans.enterprise.title");

  const accessFeatures: PlanFeature[] = [
    {
      icon: SvgFiles,
      text: t("plans.enterprise.features.documentPermissions"),
    },
    { icon: SvgHistory, text: t("plans.enterprise.features.queryHistory") },
    { icon: SvgShield, text: t("plans.enterprise.features.rbac") },
    { icon: SvgLock, text: t("plans.enterprise.features.encryption") },
    { icon: SvgKey, text: t("plans.enterprise.features.apiKeys") },
    { icon: SvgHardDrive, text: t("plans.enterprise.features.selfHosting") },
    { icon: SvgPaintBrush, text: t("plans.enterprise.features.theming") },
    { icon: SvgUsers, text: t("plans.enterprise.features.scim") },
  ];
  const organizationFeatures: PlanFeature[] = [
    {
      icon: SvgDashboard,
      text: t("plans.enterprise.features.whiteLabeling"),
    },
    { icon: SvgUserManage, text: t("plans.enterprise.features.customRoles") },
    { icon: SvgSliders, text: t("plans.enterprise.features.usageLimits") },
    {
      icon: SvgShareWebhook,
      text: t("plans.enterprise.features.hookExtensions"),
    },
    {
      icon: SvgServer,
      text: t("plans.enterprise.features.customDeployments"),
    },
    {
      icon: SvgGlobe,
      text: t("plans.enterprise.features.regionalProcessing"),
    },
    { icon: SvgHeadsetMic, text: t("plans.enterprise.features.support") },
  ];

  return (
    <Card
      padding={0}
      gap={0}
      alignItems="stretch"
      aria-label={t("plans.card.ariaLabel", { plan: title })}
      className="plan-card"
    >
      <Section
        flexDirection="column"
        alignItems="stretch"
        padding={4}
        height="fit"
      >
        <Section flexDirection="column" alignItems="start" gap={1} width="full">
          <SvgOrganization size={24} />
          <Text as="p" font="heading-section" color="text-04">
            {title}
          </Text>
        </Section>

        <div className="whitespace-pre-line min-h-9">
          <Text as="p" font="secondary-body" color="text-03">
            {t("plans.enterprise.description")}
          </Text>
        </div>

        <div className="plan-card-button">
          {isCurrentPlan ? (
            // Not a button: it states which plan you are on.
            <div className="w-full flex items-center justify-center rounded-12 p-2 bg-background-tint-00">
              <Text as="p" font="main-ui-action" color="text-03">
                {t("plans.currentPlan.label")}
              </Text>
            </div>
          ) : (
            <Section flexDirection="column" gap={0.5} height="auto">
              {onRenew && (
                <Button onClick={onRenew}>
                  {t("subscription.renewPlan.label")}
                </Button>
              )}
              <Button
                prominence={onRenew ? "secondary" : "primary"}
                href={CONTACT_SALES_URL}
                target="_blank"
                rel="noopener noreferrer"
              >
                {t("plans.enterprise.button.label")}
              </Button>
            </Section>
          )}
        </div>
      </Section>

      <div
        className="plan-card-features-container"
        data-hidden={hideFeatures ? "true" : "false"}
      >
        <Section
          flexDirection="column"
          alignItems="start"
          justifyContent="start"
          gap={4}
          padding={4}
        >
          <Text as="p" font="main-ui-body" color="text-03">
            {t("plans.enterprise.featuresPrefix")}
          </Text>
          <Section
            flexDirection="row"
            alignItems="start"
            justifyContent="start"
            gap={4}
            height="auto"
          >
            <FeatureColumn features={accessFeatures} />
            <FeatureColumn features={organizationFeatures} />
          </Section>
        </Section>
      </div>
    </Card>
  );
}
