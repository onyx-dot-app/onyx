import { View } from "react-native";

import { Button } from "@/components/ui/button";
import { LineItemButton } from "@/components/ui/line-item-button";
import { Text } from "@/components/ui/text";
import { getIconForToolId, type ToolSnapshot } from "@/chat/tools";
import SvgChevronRight from "@/icons/chevron-right";
import SvgSlash from "@/icons/slash";

interface ActionLineItemProps {
  tool: ToolSnapshot;
  isPreferred: boolean;
  isDisabled: boolean;
  // Assigned to the agent, but its backend integration isn't configured right now — the row is
  // inert (no toggle) unless it's already preferred, which stays tappable so it can be deselected.
  isUnavailable: boolean;
  sourceCounts: { enabled: number; total: number } | null;
  onPreferenceToggle: () => void;
  onToggleEnabled: () => void;
  onOpenSources: () => void;
  onClose: () => void;
}

export function ActionLineItem({
  tool,
  isPreferred,
  isDisabled,
  isUnavailable,
  sourceCounts,
  onPreferenceToggle,
  onToggleEnabled,
  onOpenSources,
  onClose,
}: ActionLineItemProps) {
  const hasSources = sourceCounts !== null;
  const blocked = isUnavailable && !isPreferred;

  function handlePress() {
    if (isUnavailable) {
      onPreferenceToggle();
      onClose();
      return;
    }
    if (isDisabled) onToggleEnabled();
    onPreferenceToggle();
    // Preferring search is when its sources matter, so drill in instead of dismissing.
    if (hasSources && !isPreferred) onOpenSources();
    else onClose();
  }

  const showCount =
    sourceCounts !== null &&
    isPreferred &&
    sourceCounts.enabled > 0 &&
    sourceCounts.enabled < sourceCounts.total;

  return (
    <LineItemButton
      icon={getIconForToolId(tool.in_code_tool_id)}
      title={tool.display_name || tool.name}
      titleMaxLines={1}
      description={
        isUnavailable
          ? "Ask an admin to configure this."
          : "Prefer this tool; use is optional."
      }
      sizePreset="main-ui"
      variant="section"
      disabled={blocked}
      className={isPreferred ? "bg-background-tint-02" : undefined}
      // Mobile Text has no strikethrough (web's off-state), so an off/unavailable tool reads muted.
      color={
        isDisabled || (isUnavailable && !isPreferred) ? "muted" : "default"
      }
      onPress={handlePress}
      rightChildren={
        <View className="flex-row items-center gap-2">
          {showCount ? (
            <Text font="secondary-body" color="text-03">
              {`${sourceCounts.enabled} of ${sourceCounts.total}`}
            </Text>
          ) : null}

          {!isUnavailable ? (
            <Button
              icon={SvgSlash}
              prominence="tertiary"
              size="sm"
              accessibilityLabel={isDisabled ? "Enable" : "Disable"}
              onPress={onToggleEnabled}
            />
          ) : null}

          {hasSources ? (
            <Button
              icon={SvgChevronRight}
              prominence="tertiary"
              size="sm"
              accessibilityLabel="Configure Sources"
              onPress={onOpenSources}
            />
          ) : null}
        </View>
      }
    />
  );
}
