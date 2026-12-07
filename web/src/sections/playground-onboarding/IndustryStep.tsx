"use client";

import { useState } from "react";
import { Button, Card } from "@opal/components";
import { SvgOrganization } from "@opal/icons";
import { Content, Section } from "@opal/layouts";
import { CardLoader } from "@opal/loaders";
import { useTranslations } from "next-intl";
import type {
  Industry,
  OnboardingUpdate,
  PlaygroundOnboarding,
} from "@/lib/playground-onboarding/types";
import ChoiceList from "@/sections/playground-onboarding/ChoiceList";
import QuestionHead from "@/sections/playground-onboarding/QuestionHead";

const INDUSTRIES: Industry[] = [
  "software",
  "financial_services",
  "healthcare",
  "manufacturing",
  "retail",
  "education",
  "professional_services",
  "other",
];

interface IndustryStepProps {
  record: PlaygroundOnboarding;
  /** The company lookup is still running. */
  lookupPending: boolean;
  disabled: boolean;
  /** Called with the answer; the gate moves to the next step. */
  onAnswer: (update: OnboardingUpdate) => void;
}

/** Confirms the company found from the email domain, or asks for the
 * industry when none was found or the creator says it is not theirs. */
export default function IndustryStep({
  record,
  lookupPending,
  disabled,
  onAnswer,
}: IndustryStepProps) {
  const t = useTranslations("onboarding.playground.industry");
  const [picking, setPicking] = useState(false);
  const company = record.company;

  if (lookupPending) {
    return (
      <>
        <QuestionHead title={t("title")} description={t("lookingUp")} loading />
        <CardLoader />
      </>
    );
  }

  if (company?.industry && !picking) {
    const industry = company.industry;
    // People Data Labs sends industries in lower case.
    const shownIndustry = industry.charAt(0).toUpperCase() + industry.slice(1);
    return (
      <>
        <QuestionHead
          title={t("confirm.title")}
          description={t("confirm.description")}
        />
        <Card border="solid" rounding={4} padding={4}>
          <Content
            font="main-content-emphasis"
            icon={SvgOrganization}
            title={company.company_name}
            description={
              company.size
                ? t("confirm.detail", {
                    industry: shownIndustry,
                    size: company.size,
                  })
                : shownIndustry
            }
          />
        </Card>
        <Section alignItems="stretch" gap={2} height="fit">
          <Button
            width="full"
            disabled={disabled}
            onClick={() => onAnswer({ company_confirmed: true, industry })}
          >
            {t("confirm.yes")}
          </Button>
          <Button
            prominence="secondary"
            width="full"
            disabled={disabled}
            onClick={() => setPicking(true)}
          >
            {t("confirm.no")}
          </Button>
        </Section>
      </>
    );
  }

  return (
    <>
      <QuestionHead
        title={t("title")}
        description={company ? t("pickDescription") : t("notFoundDescription")}
      />
      <ChoiceList
        layout="grid"
        choices={INDUSTRIES.map((value) => ({
          value,
          title: t(`choices.${value}`),
        }))}
        selected={record.industry}
        disabled={disabled}
        onPick={(industry) =>
          onAnswer({
            industry,
            // Recorded only when the creator turned the company down.
            ...(picking && { company_confirmed: false }),
          })
        }
      />
    </>
  );
}
