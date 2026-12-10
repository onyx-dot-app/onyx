"use client";

import { useRef, useState } from "react";
import { Section, toast } from "@opal/layouts";
import { useTranslations } from "next-intl";
import type { KeyedMutator } from "swr";
import { BlockingScreen } from "@/layouts/BlockingScreen";
import { usePlaygroundOnboarding } from "@/lib/playground-onboarding/hooks";
import { nextStep, previousStep } from "@/lib/playground-onboarding/steps";
import { updateOnboarding } from "@/lib/playground-onboarding/svc";
import type {
  OnboardingUpdate,
  PlaygroundOnboarding,
} from "@/lib/playground-onboarding/types";
import { useUser } from "@/providers/UserProvider";
import OnboardingCard from "@/sections/playground-onboarding/OnboardingCard";
import QuestionStep from "@/sections/playground-onboarding/QuestionStep";

/** The playground's onboarding over the app, for the workspace creator until
 * they finish it. */
export default function PlaygroundOnboardingGate() {
  const { user } = useUser();
  const { record, mutate } = usePlaygroundOnboarding();

  if (!user || !record || record.owner_user_id !== user.id) return null;
  return <Onboarding record={record} mutate={mutate} />;
}

interface OnboardingProps {
  record: PlaygroundOnboarding;
  mutate: KeyedMutator<PlaygroundOnboarding | null>;
}

function Onboarding({ record, mutate }: OnboardingProps) {
  const t = useTranslations("onboarding.playground");
  const [saving, setSaving] = useState(false);
  // One save at a time: two would race to set the step. The ref also holds
  // back a second click in the same tick.
  const savingRef = useRef(false);

  async function save(update: OnboardingUpdate): Promise<void> {
    if (savingRef.current) return;
    savingRef.current = true;
    setSaving(true);
    try {
      await mutate(updateOnboarding(update), { revalidate: false });
    } catch {
      toast.error(t("saveFailed.error"));
    } finally {
      savingRef.current = false;
      setSaving(false);
    }
  }

  /** Saves an answer and moves to the next step. */
  function answer(update: OnboardingUpdate): void {
    void save({ ...update, step: nextStep(record.step) });
  }

  let content: React.ReactNode;
  switch (record.step) {
    case "role":
    case "team_size":
    case "use_case":
      content = (
        <QuestionStep
          field={record.step}
          record={record}
          disabled={saving}
          onAnswer={answer}
        />
      );
      break;
    case "industry":
    case "source":
    case "indexing":
    case "done":
      return null;
    default: {
      const unhandled: never = record.step;
      return unhandled;
    }
  }

  const back = previousStep(record.step);
  return (
    <BlockingScreen>
      {/* 43rem leaves the card's content 37rem wide: past CardGrid's 36rem
          step, so the longer lists show two columns. */}
      <Section height="fit" padding={4} className="max-w-[43rem]">
        <OnboardingCard
          step={record.step}
          onBack={back && (() => void save({ step: back }))}
          backDisabled={saving}
        >
          {content}
        </OnboardingCard>
      </Section>
    </BlockingScreen>
  );
}
