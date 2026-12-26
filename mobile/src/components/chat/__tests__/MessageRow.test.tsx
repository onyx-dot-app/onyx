import { describe, expect, it, jest } from "@jest/globals";
import { render, screen } from "@testing-library/react-native";

import { makePacket } from "@/chat/__tests__/fixtures";
import type { Message } from "@/chat/interfaces";
import { MessageRow } from "@/components/chat/MessageRow";

// These reach native modules that jest cannot load. StreamingMarkdown renders its text instead.
jest.mock("@/state/storage");
jest.mock("@/components/chat/StreamingMarkdown", () => {
  const { Text } = jest.requireActual<typeof import("@/components/ui/text")>(
    "@/components/ui/text",
  );
  return {
    StreamingMarkdown: ({ content }: { content: string }) => (
      <Text>{content}</Text>
    ),
  };
});
jest.mock("expo-router", () => ({ router: { navigate: jest.fn() } }));
jest.mock("@/components/avatars/AgentAvatar", () => ({
  AgentAvatar: () => null,
}));

jest.mock("@/components/chat/widgets/VisualCard", () => {
  const { Text } = jest.requireActual<typeof import("@/components/ui/text")>(
    "@/components/ui/text",
  );
  return { VisualCard: ({ title }: { title: string }) => <Text>{title}</Text> };
});
jest.mock("@/components/chat/widgets/MermaidCard", () => {
  const { Text } = jest.requireActual<typeof import("@/components/ui/text")>(
    "@/components/ui/text",
  );
  return { MermaidCard: ({ code }: { code: string }) => <Text>{code}</Text> };
});

describe("MessageRow", () => {
  it("renders nothing for an automatic follow-up's hidden question", () => {
    const node: Message = {
      nodeId: 3,
      messageId: 3,
      message: "Subagent results",
      type: "agent_results",
      files: [],
      parentNodeId: 2,
      childrenNodeIds: [4],
      latestChildNodeId: 4,
      packets: [],
    };

    const view = render(<MessageRow node={node} agent={null} />);

    expect(view.toJSON()).toBeNull();
  });

  it("renders a replaced packet list of the same length", () => {
    const files: Message["files"] = [];
    const answer = (content: string): Message => ({
      nodeId: 2,
      messageId: 2,
      message: "",
      type: "assistant",
      files,
      parentNodeId: 1,
      childrenNodeIds: [],
      latestChildNodeId: null,
      packets: [
        makePacket({ type: "message_start", id: "m", content }),
        makePacket({ type: "stop" }),
      ],
    });

    const view = render(<MessageRow node={answer("Partial")} agent={null} />);
    expect(screen.getByText("Partial")).toBeTruthy();

    view.rerender(<MessageRow node={answer("Replayed answer")} agent={null} />);

    expect(screen.getByText("Replayed answer")).toBeTruthy();
  });
});

it("places visuals and closed diagrams among the surrounding answer text", () => {
  const node: Message = {
    nodeId: 2,
    messageId: 2,
    message: "",
    type: "assistant",
    files: [],
    parentNodeId: 1,
    childrenNodeIds: [],
    latestChildNodeId: null,
    packets: [
      makePacket({ type: "message_start", id: "a", content: "Intro" }),
      makePacket(
        {
          type: "show_widget_start",
          title: "Visual",
          widget_code: "<svg/>",
          complete: true,
        },
        1,
      ),
      makePacket(
        {
          type: "message_start",
          id: "b",
          content:
            "Later\n```mermaid\ngraph LR\n```\nEnd\n```mermaid\ngraph TD",
        },
        2,
      ),
      makePacket({ type: "stop" }, 2),
    ],
  };
  const delta = makePacket(
    {
      type: "tool_call_argument_delta",
      tool_type: "show_widget",
      tool_id: "a",
      argument_deltas: { title: "draw" },
    },
    1,
  );
  const live = (packets: Message["packets"]) => (
    <MessageRow node={{ ...node, packets }} agent={null} />
  );
  const view = render(live([delta]));
  expect(screen.getByText("draw")).toBeTruthy();
  view.rerender(live([delta, delta]));
  expect(screen.getByText("drawdraw")).toBeTruthy();
  view.rerender(<MessageRow node={node} agent={null} />);
  expect(screen.queryByText("drawdraw")).toBeNull();
  const blocks = screen.getAllByText(/Intro|Visual|Later|graph LR|End/);
  expect(blocks.map((block) => block.props.children)).toEqual([
    "Intro",
    "Visual",
    "Later\n",
    "graph LR",
    "End\n```mermaid\ngraph TD",
  ]);
});
