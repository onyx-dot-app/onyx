import { expect, it, jest } from "@jest/globals";
import { render, screen } from "@testing-library/react-native";
import { makePacket } from "@/chat/__tests__/fixtures";
import { TimelineRendererComponent } from "@/components/chat/timeline/TimelineRendererComponent";
import { TimelineStepComposer } from "@/components/chat/timeline/TimelineStepComposer";

jest.mock("expo-router", () => ({ router: {} }));
jest.mock("@/components/chat/StreamingMarkdown", () => ({
  StreamingMarkdown: () => null,
}));

it.each([
  {
    message: "Invalid checklist",
    data: { error: "fallback" },
    detail: "Invalid checklist",
  },
  {
    message: null,
    data: { error: "Issue is locked" },
    detail: "Issue is locked",
  },
  { message: null, data: null, detail: null },
])(
  "shows the tool name and public error ($detail) for a failed call",
  ({ message, data, detail }) => {
    const packets = [
      makePacket({
        type: "custom_tool_delta",
        tool_name: "update_plan",
        response_type: "error",
        data,
        error: message
          ? {
              is_auth_error: false,
              status_code: null,
              message,
            }
          : null,
      }),
      makePacket({ type: "section_end" }),
    ];
    render(
      <TimelineRendererComponent
        packets={packets}
        chatState={{ agent: null }}
        animate={false}
        stopPacketSeen
      >
        {(results) => (
          <TimelineStepComposer
            results={results}
            isSingleStep
            isFirstStep
            isLastStep
          />
        )}
      </TimelineRendererComponent>,
    );
    expect(screen.getByText("update_plan failed")).toBeTruthy();
    if (detail) expect(screen.getByText(detail)).toBeTruthy();
    expect(screen.queryByText("fallback")).toBeNull();
  },
);
