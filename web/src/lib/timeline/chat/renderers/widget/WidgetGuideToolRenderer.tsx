import { useFormatter, useTranslations } from "next-intl";
import { STEP_ICONS } from "@/lib/timeline/icons";
import {
  PacketType,
  type WidgetGuideToolPacket,
} from "@/app/app/services/streamingModels";
import type { MessageRenderer } from "@/lib/timeline/chat/message/messageComponents/types";
import { hasToolError } from "@/lib/timeline/chat/message/messageComponents/toolDisplayHelpers";

/** The model read the visuals guide: one line that names its modules. */
export const WidgetGuideToolRenderer: MessageRenderer<
  WidgetGuideToolPacket,
  {}
> = ({ packets, children }) => {
  const t = useTranslations("chat.messages.widget.guide");
  const format = useFormatter();
  const modules = packets.flatMap(({ obj }) =>
    obj.type === PacketType.WIDGET_GUIDE_START ? obj.modules : []
  );

  return children([
    {
      icon: STEP_ICONS.read,
      status: t("reading"),
      doneStatus: hasToolError(packets)
        ? t("failed")
        : modules.length > 0
          ? t("readModules", {
              modules: format.list(modules, { type: "unit" }),
            })
          : t("read"),
      supportsCollapsible: false,
      content: null,
    },
  ]);
};
