import { View } from "react-native";

import { ActionsMenu } from "@/components/chat/ActionsMenu";
import { SelectButton } from "@/components/ui/select-button";
import { getIconForToolId } from "@/chat/tools";
import { useComposerTools } from "@/state/ComposerToolsProvider";

const PREFERRED_PILL_MAX_WIDTH = 132;

export function ToolbarControls() {
  const { actionTools, preferredToolId, togglePreferredTool, disabledToolIds } =
    useComposerTools();

  const preferredTool = actionTools.find(
    (tool) => tool.id === preferredToolId && !disabledToolIds.includes(tool.id),
  );

  return (
    <View className="min-w-0 shrink flex-row items-center gap-8">
      <ActionsMenu />

      {preferredTool ? (
        <View className="shrink" style={{ maxWidth: PREFERRED_PILL_MAX_WIDTH }}>
          <SelectButton
            icon={getIconForToolId(preferredTool.in_code_tool_id)}
            state="selected"
            onPress={() => togglePreferredTool(preferredTool.id)}
            accessibilityLabel={`${preferredTool.display_name || preferredTool.name} (preferred)`}
          >
            {preferredTool.display_name || preferredTool.name}
          </SelectButton>
        </View>
      ) : null}
    </View>
  );
}
