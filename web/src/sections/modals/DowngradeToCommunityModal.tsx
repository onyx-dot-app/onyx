"use client";

import { useNavigation } from "@opal/navigation";
import { useState } from "react";
import { useTranslations } from "next-intl";
import { Button, MessageCard, Text } from "@opal/components";
import { SvgArrowDownCircle } from "@opal/icons";
import { ConfirmationModalLayout, toast, Section } from "@opal/layouts";
import { markdown } from "@opal/utils";
import { downgradeToCommunity } from "@/lib/billing";

const CHANGE_KEYS = [
  "modal.madePublic.text",
  "modal.deleted.text",
  "modal.disabled.text",
  "modal.reset.text",
] as const;

interface DowngradeToCommunityModalProps {
  onClose: () => void;
}

export default function DowngradeToCommunityModal({
  onClose,
}: DowngradeToCommunityModalProps) {
  const t = useTranslations("admin.billing.downgrade");
  const [isDowngrading, setIsDowngrading] = useState(false);
  const navigation = useNavigation();

  async function handleDowngrade() {
    setIsDowngrading(true);
    try {
      await downgradeToCommunity();
      navigation.reload();
    } catch (error) {
      toast.error(t("failed.text"), {
        description: error instanceof Error ? error.message : undefined,
      });
      setIsDowngrading(false);
    }
  }

  return (
    <ConfirmationModalLayout
      icon={SvgArrowDownCircle}
      color="warning"
      title={t("modal.title")}
      description={t("modal.description")}
      onClose={isDowngrading ? undefined : onClose}
      submit={
        <Button
          variant="danger"
          disabled={isDowngrading}
          onClick={handleDowngrade}
        >
          {isDowngrading
            ? t("modal.confirmButton.loading")
            : t("modal.confirmButton.label")}
        </Button>
      }
    >
      <Section gap={1} alignItems="start" height="auto">
        <Section gap={0.5} alignItems="start" height="auto">
          <Text as="p" font="main-ui-body" color="text-03">
            {markdown(t("modal.intro.text"))}
          </Text>
          <Text as="p" font="main-ui-body" color="text-03">
            {t("modal.changes.text")}
          </Text>
          <ul className="list-disc space-y-0.5 ps-5">
            {CHANGE_KEYS.map((key) => (
              <Text key={key} as="li" font="main-ui-body" color="text-03">
                {markdown(t(key))}
              </Text>
            ))}
          </ul>
        </Section>
        <MessageCard
          variant="warning"
          outerPadding={1}
          innerPadding={1}
          titleMaxLines={undefined}
          title={markdown(t("modal.warning.text"))}
        />
      </Section>
    </ConfirmationModalLayout>
  );
}
