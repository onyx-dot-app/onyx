"use client";

import { useParams } from "@opal/navigation";
import { useTranslations } from "next-intl";
import { StandardAnswerCreationForm } from "@/app/ee/admin/standard-answer/StandardAnswerCreationForm";
import {
  useStandardAnswers,
  useStandardAnswerCategories,
} from "@/app/ee/admin/standard-answer/hooks";
import { ErrorCallout } from "@/components/ErrorCallout";
import { SettingsLayouts } from "@opal/layouts";
import { ADMIN_ROUTES } from "@/lib/admin-routes";

const route = ADMIN_ROUTES.STANDARD_ANSWERS;

function Body({ id }: { id: string }) {
  const t = useTranslations("admin.standardAnswers");
  const { data: standardAnswers, error: answersError } = useStandardAnswers();
  const { data: standardAnswerCategories, error: categoriesError } =
    useStandardAnswerCategories();

  if (answersError || categoriesError || !standardAnswerCategories) {
    return (
      <ErrorCallout
        errorTitle={t("errors.genericTitle.title")}
        errorMsg={t("errors.fetchAnswersFailed.message")}
      />
    );
  }

  const standardAnswer = standardAnswers?.find(
    (answer) => answer.id.toString() === id
  );

  if (!standardAnswer) {
    return (
      <ErrorCallout
        errorTitle={t("errors.genericTitle.title")}
        errorMsg={t("errors.notFound.message", { id })}
      />
    );
  }

  return (
    <StandardAnswerCreationForm
      standardAnswerCategories={standardAnswerCategories}
      existingStandardAnswer={standardAnswer}
    />
  );
}

export default function Page() {
  const t = useTranslations("admin.standardAnswers");
  const params = useParams<{ id: string }>();

  const { isLoading: answersLoading } = useStandardAnswers();
  const { isLoading: categoriesLoading } = useStandardAnswerCategories();
  return (
    <SettingsLayouts.Root loading={answersLoading || categoriesLoading}>
      <SettingsLayouts.Header
        icon={route.icon}
        title={t("editPage.title")}
        cancel
        divider
      />
      <SettingsLayouts.Body>
        <Body id={params.id} />
      </SettingsLayouts.Body>
    </SettingsLayouts.Root>
  );
}
