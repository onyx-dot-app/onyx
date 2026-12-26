import { Button, Text } from "@opal/components";
import { SvgChevronLeft, SvgChevronRight } from "@opal/icons";
import { useTranslations } from "next-intl";

interface MessageSwitcherProps {
  currentPage: number;
  totalPages: number;
  handlePrevious: () => void;
  handleNext: () => void;
  disableForStreaming?: boolean;
}

export default function MessageSwitcher({
  currentPage,
  totalPages,
  handlePrevious,
  handleNext,
  disableForStreaming,
}: MessageSwitcherProps) {
  const t = useTranslations("chat.messages");
  const disabledTooltip = t("messageSwitcher.disabledWhileStreaming.tooltip");
  return (
    <div
      className="flex flex-row items-center gap-1"
      data-testid="MessageSwitcher/container"
    >
      <Button
        disabled={disableForStreaming || currentPage <= 1}
        aria-label={t("messageSwitcher.previousButton.tooltip")}
        icon={SvgChevronLeft}
        onClick={handlePrevious}
        prominence="tertiary"
        size="md"
        tooltip={
          disableForStreaming
            ? disabledTooltip
            : t("messageSwitcher.previousButton.tooltip")
        }
      />

      <div className="flex flex-row items-center justify-center">
        <Text as="p" font="secondary-body" color="text-03">
          {String(currentPage)}
        </Text>
        <Text as="p" font="secondary-body" color="text-03">
          /
        </Text>
        <Text as="p" font="secondary-body" color="text-03">
          {String(totalPages)}
        </Text>
      </div>

      <Button
        disabled={disableForStreaming || currentPage >= totalPages}
        aria-label={t("messageSwitcher.nextButton.tooltip")}
        icon={SvgChevronRight}
        onClick={handleNext}
        prominence="tertiary"
        size="md"
        tooltip={
          disableForStreaming
            ? disabledTooltip
            : t("messageSwitcher.nextButton.tooltip")
        }
      />
    </div>
  );
}
