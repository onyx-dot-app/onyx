import { useFormatter, useTranslations } from "next-intl";
import { codeSpan, markdown } from "@opal/utils";
import { STEP_ICONS } from "@/lib/timeline/icons";
import {
  PacketType,
  SHOW_WIDGET_TOOL_TYPE,
  type ShowWidgetToolPacket,
  type WidgetGuideToolPacket,
} from "@/app/app/services/streamingModels";
import type { MessageRenderer } from "@/lib/timeline/chat/message/messageComponents/types";
import { hasToolError } from "@/lib/timeline/chat/message/messageComponents/toolDisplayHelpers";

/**
 * One visual in the timeline, on one line. The visual itself shows in the
 * answer, right after this step (`WidgetCard`).
 */
export const ShowWidgetToolRenderer: MessageRenderer<
  ShowWidgetToolPacket,
  {}
> = ({ packets, children }) => {
  const t = useTranslations("chat.messages.widget.step");
  let title = "";
  let complete = false;
  for (const { obj } of packets) {
    if (obj.type === PacketType.SHOW_WIDGET_START) {
      title = obj.title;
      complete = obj.complete;
    } else if (
      obj.type === PacketType.TOOL_CALL_ARGUMENT_DELTA &&
      obj.tool_type === SHOW_WIDGET_TOOL_TYPE
    ) {
      title += String(obj.argument_deltas.title ?? "");
    }
  }
  const name = codeSpan(title);

  return children([
    {
      icon: STEP_ICONS.visual,
      status: title
        ? markdown(t("drawing", { title: name }))
        : t("drawingUntitled"),
      // A call with no complete start packet was stopped or refused.
      doneStatus: complete
        ? markdown(t("drew", { title: name }))
        : hasToolError(packets)
          ? t("failed")
          : t("stopped"),
      supportsCollapsible: false,
      content: null,
    },
  ]);
};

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
