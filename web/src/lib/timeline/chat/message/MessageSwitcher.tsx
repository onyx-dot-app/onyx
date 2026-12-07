import { Button, Text } from "@opal/components";
import { SvgChevronLeft, SvgChevronRight } from "@opal/icons";
import { useTranslations } from "next-intl";

interface MessageSwitcherProps {
  currentPage: number;
  totalPages: number;
  handlePrevious: () => void;
  handleNext: () => void;
  disableForStreaming?: boolean;
  /** Matches the row it sits in. `sm` also uses the larger body font. */
  size?: "xs" | "sm";
}

export default function MessageSwitcher({
  currentPage,
  totalPages,
  handlePrevious,
  handleNext,
  disableForStreaming,
  size = "xs",
}: MessageSwitcherProps) {
  const t = useTranslations("chat.messages");
  const disabledTooltip = t("messageSwitcher.disabledWhileStreaming.tooltip");
  const handle = (num: number, callback: () => void) =>
    disableForStreaming
      ? undefined
      : currentPage === num
        ? undefined
        : callback;
  const previous = handle(1, handlePrevious);
  const next = handle(totalPages, handleNext);
  const font = size === "sm" ? "main-ui-body" : "secondary-body";

  return (
    <div
      className="flex flex-row items-center gap-1"
      data-testid="MessageSwitcher/container"
    >
      <Button
        disabled={disableForStreaming}
        icon={SvgChevronLeft}
        onClick={previous}
        prominence="tertiary"
        size={size}
        tooltip={
          disableForStreaming
            ? disabledTooltip
            : t("messageSwitcher.previousButton.tooltip")
        }
      />

      <div className="flex flex-row items-center justify-center">
        <Text as="p" font={font} color="text-03">
          {String(currentPage)}
        </Text>
        <Text as="p" font={font} color="text-03">
          /
        </Text>
        <Text as="p" font={font} color="text-03">
          {String(totalPages)}
        </Text>
      </div>

      <Button
        disabled={disableForStreaming}
        icon={SvgChevronRight}
        onClick={next}
        prominence="tertiary"
        size={size}
        tooltip={
          disableForStreaming
            ? disabledTooltip
            : t("messageSwitcher.nextButton.tooltip")
        }
      />
    </div>
  );
}
