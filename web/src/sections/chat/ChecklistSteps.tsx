import { useTranslations } from "next-intl";
import { Text } from "@opal/components";
import type { responseChecklist } from "@onyx-ai/shared/utils";

export default function ChecklistSteps({
  steps,
}: {
  steps: NonNullable<ReturnType<typeof responseChecklist>>;
}) {
  const t = useTranslations("chat.activity.checklist");
  return (
    <ol className="space-y-1">
      {steps.map(({ step, status }, index) => (
        <li key={index}>
          <Text as="p">
            {t("step", {
              step,
              status: t(status),
            })}
          </Text>
        </li>
      ))}
    </ol>
  );
}
