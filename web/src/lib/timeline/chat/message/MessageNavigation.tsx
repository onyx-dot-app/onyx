import { Button } from "@opal/components";
import { useTranslations } from "next-intl";

export default function MessageNavigation({
  speaker,
  actionsId,
}: {
  speaker: "user" | "assistant";
  actionsId?: string;
}) {
  const t = useTranslations("chat.messages.navigation");
  return (
    <>
      <h2 className="sr-only">{t(speaker)}</h2>
      {actionsId && (
        <div className="sr-only focus-within:not-sr-only focus-within:absolute focus-within:z-10">
          <Button
            prominence="secondary"
            onClick={() =>
              document
                .getElementById(actionsId)
                ?.querySelector<HTMLElement>(
                  'button:not(:disabled):not([aria-disabled="true"])'
                )
                ?.focus()
            }
          >
            {t("actions")}
          </Button>
        </div>
      )}
    </>
  );
}
