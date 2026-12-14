"use client";

import { Button, Card, ProgressBar, Text } from "@opal/components";
import { SvgArrowLeft } from "@opal/icons";
import { Section } from "@opal/layouts";
import { useTranslations } from "next-intl";
import { Logo } from "@/lib/app/components/Logo";
import {
  ONBOARDING_STEPS,
  stepNumber,
} from "@/lib/playground-onboarding/steps";
import type { OnboardingStep } from "@/lib/playground-onboarding/types";

const LOGO_SIZE_PX = 28;

interface OnboardingCardProps {
  step: OnboardingStep;
  /** Shows a Back button that calls it. */
  onBack?: () => void;
  /** Holds Back while an answer saves. */
  backDisabled?: boolean;
  children: React.ReactNode;
}

/** The onboarding's card: the logo and "Step n of 5" on top, the step below. */
export default function OnboardingCard({
  step,
  onBack,
  backDisabled = false,
  children,
}: OnboardingCardProps) {
  const t = useTranslations("onboarding.playground");
  const number = stepNumber(step);

  return (
    <Card padding={8} rounding={4} border="solid" shadow="lg">
      <Section alignItems="stretch" gap={6} height="fit">
        <Section flexDirection="row" justifyContent="between" height="fit">
          <Logo size={LOGO_SIZE_PX} />
          {number !== undefined && (
            <Section alignItems="end" gap={1.5} width={12} height="fit">
              <Text as="p" font="secondary-body" color="text-03">
                {t("progress.text", {
                  step: number,
                  total: ONBOARDING_STEPS.length,
                })}
              </Text>
              <ProgressBar value={number} max={ONBOARDING_STEPS.length} />
            </Section>
          )}
        </Section>
        {onBack && (
          // Lines the button's text up with the heading below it.
          <Section alignItems="start" height="fit" className="-ms-2 -mb-2">
            <Button
              prominence="tertiary"
              icon={SvgArrowLeft}
              disabled={backDisabled}
              onClick={onBack}
            >
              {t("back.label")}
            </Button>
          </Section>
        )}
        {children}
      </Section>
    </Card>
  );
}
