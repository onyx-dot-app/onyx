"use client";

import { useTranslations } from "next-intl";
import { Button, MessageCard } from "@opal/components";
import { SvgEdit } from "@opal/icons";

interface EditMessageBannerProps {
  onCancel: () => void;
}

/** Says that the composer holds a queued message to edit, with Cancel at the
 *  end of `MessageCard`'s `ContentAction` row. */
export function EditMessageBanner({ onCancel }: EditMessageBannerProps) {
  const t = useTranslations("chat.input.editMessageBanner");
  return (
    <div data-testid="edit-message-banner" className="mb-1.5">
      <MessageCard
        variant="info"
        icon={SvgEdit}
        outerPadding={1}
        innerPadding={1}
        title={t("label")}
        center
        rightChildren={
          <Button
            size="sm"
            prominence="tertiary"
            aria-label={t("cancelButton.ariaLabel")}
            onClick={onCancel}
          >
            {t("cancelButton.label")}
          </Button>
        }
      />
    </div>
  );
}
