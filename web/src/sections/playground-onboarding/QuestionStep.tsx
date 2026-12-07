"use client";

import {
  SvgBookOpen,
  SvgCode,
  SvgHeadsetMic,
  SvgHelpCircle,
  SvgLineChartUp,
  SvgUser,
  SvgUserShield,
  SvgUsers,
} from "@opal/icons";
import type { IconFunctionComponent } from "@opal/types";
import { useTranslations } from "next-intl";
import type {
  OnboardingRole,
  OnboardingUpdate,
  PlaygroundOnboarding,
  TeamSize,
  UseCase,
} from "@/lib/playground-onboarding/types";
import ChoiceList from "@/sections/playground-onboarding/ChoiceList";
import QuestionHead from "@/sections/playground-onboarding/QuestionHead";

export type QuestionField = "role" | "team_size" | "use_case";

const ROLES: { value: OnboardingRole; icon: IconFunctionComponent }[] = [
  { value: "head_of_it_engineering_or_knowledge", icon: SvgUserShield },
  { value: "manager_or_team_lead", icon: SvgUsers },
  { value: "individual_contributor", icon: SvgUser },
  { value: "other", icon: SvgHelpCircle },
];

const TEAM_SIZES: TeamSize[] = [
  "just_me",
  "two_to_ten",
  "eleven_to_fifty",
  "fifty_one_to_two_hundred",
  "more_than_two_hundred",
];

const USE_CASES: { value: UseCase; icon: IconFunctionComponent }[] = [
  { value: "hr", icon: SvgBookOpen },
  { value: "engineering", icon: SvgCode },
  { value: "support", icon: SvgHeadsetMic },
  { value: "sales", icon: SvgLineChartUp },
  { value: "other", icon: SvgHelpCircle },
];

interface QuestionStepProps {
  field: QuestionField;
  record: PlaygroundOnboarding;
  disabled: boolean;
  /** Called with the answer; the gate moves to the next step. */
  onAnswer: (update: OnboardingUpdate) => void;
}

/** One of the tap-to-answer questions: role, team size or use case. */
export default function QuestionStep({
  field,
  record,
  disabled,
  onAnswer,
}: QuestionStepProps) {
  const t = useTranslations("onboarding.playground");

  if (field === "role") {
    return (
      <>
        <QuestionHead
          title={t("role.title")}
          description={t("role.description")}
        />
        <ChoiceList
          choices={ROLES.map(({ value, icon }) => ({
            value,
            icon,
            title: t(`role.choices.${value}`),
          }))}
          selected={record.role}
          disabled={disabled}
          onPick={(role) => onAnswer({ role })}
        />
      </>
    );
  }
  if (field === "team_size") {
    return (
      <>
        <QuestionHead
          title={t("teamSize.title")}
          description={t("teamSize.description")}
        />
        <ChoiceList
          choices={TEAM_SIZES.map((value) => ({
            value,
            title: t(`teamSize.choices.${value}`),
          }))}
          selected={record.team_size}
          disabled={disabled}
          onPick={(team_size) => onAnswer({ team_size })}
        />
      </>
    );
  }
  return (
    <>
      <QuestionHead
        title={t("useCase.title")}
        description={t("useCase.description")}
      />
      <ChoiceList
        layout="grid"
        choices={USE_CASES.map(({ value, icon }) => ({
          value,
          icon,
          title: t(`useCase.choices.${value}.title`),
          description: t(`useCase.choices.${value}.example`),
        }))}
        selected={record.use_case}
        disabled={disabled}
        onPick={(use_case) => onAnswer({ use_case })}
      />
    </>
  );
}
