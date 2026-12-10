import { expect, it, jest } from "@jest/globals";
import { render, screen } from "@testing-library/react-native";
import { makePacket } from "@/chat/__tests__/fixtures";
import { TimelineRendererComponent } from "@/components/chat/timeline/TimelineRendererComponent";
import { TimelineStepComposer } from "@/components/chat/timeline/TimelineStepComposer";

jest.mock("expo-router", () => ({ router: {} }));
jest.mock("@/components/chat/StreamingMarkdown", () => ({
  StreamingMarkdown: () => null,
}));

it("shows the tool name and public error when the failed call is the only step", () => {
  const packets = [
    makePacket({
      type: "custom_tool_delta",
      tool_name: "update_plan",
      response_type: "error",
      error: {
        is_auth_error: false,
        status_code: null,
        message: "Invalid checklist",
      },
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
  expect(screen.getByText("Invalid checklist")).toBeTruthy();
});
