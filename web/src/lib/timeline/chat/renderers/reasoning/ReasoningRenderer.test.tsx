import { render, screen } from "@tests/setup/test-utils";
import { toPlainString } from "@opal/components/text/InlineMarkdown";
import { ReasoningRenderer } from "@/lib/timeline/chat/renderers/reasoning/ReasoningRenderer";
import {
  FullChatState,
  RenderType,
} from "@/lib/timeline/chat/message/messageComponents/types";
import type { MinimalAgent } from "@/lib/agents/types";
import {
  PacketType,
  ReasoningPacket,
} from "@/app/app/services/streamingModels";
import {
  reasoningBody,
  reasoningPreview,
} from "@/lib/timeline/chat/renderers/reasoning/reasoningPreview";

const agent: MinimalAgent = {
  id: 0,
  name: "Assistant",
  description: "",
  tools: [],
  starter_messages: null,
  document_sets: [],
  is_public: true,
  is_listed: true,
  display_priority: null,
  is_featured: false,
  builtin_persona: true,
  owner: null,
  owner_group: null,
  user_permission: "VIEWER",
};
const chatState: FullChatState = { agent };
const placement = { turn_index: 0 };

function reasoningPackets(text: string, ended: boolean): ReasoningPacket[] {
  const packets: ReasoningPacket[] = [
    { placement, obj: { type: PacketType.REASONING_START } },
  ];
  if (text) {
    packets.push({
      placement,
      obj: { type: PacketType.REASONING_DELTA, reasoning: text },
    });
  }
  if (ended) packets.push({ placement, obj: { type: PacketType.SECTION_END } });
  return packets;
}

function renderReasoning(text: string, ended: boolean) {
  return render(
    <ReasoningRenderer
      packets={reasoningPackets(text, ended)}
      nestedCalls={[]}
      state={chatState}
      onComplete={() => {}}
      renderType={RenderType.FULL}
      animate={false}
      stopPacketSeen={ended}
    >
      {(results) => (
        <section>
          <p data-testid="running">{toPlainString(results[0]?.status ?? "")}</p>
          <p data-testid="done">
            {toPlainString(results[0]?.doneStatus ?? "")}
          </p>
          <div data-testid="body">{results[0]?.content}</div>
        </section>
      )}
    </ReasoningRenderer>
  );
}

const TWO_SECTIONS =
  "**Planning the answer**\n\nI will list the steps.\n\n**Checking sources**\n\nNow I read.";

test.each([
  { name: "running", ended: false },
  { name: "finished", ended: true },
])("a $name reasoning step keeps its latest section title", ({ ended }) => {
  renderReasoning(TWO_SECTIONS, ended);
  expect(screen.getByTestId("running")).toHaveTextContent("Checking sources");
  expect(screen.getByTestId("done")).toHaveTextContent("Checking sources");
  // The earlier section's title stays in the body.
  expect(screen.getByTestId("body")).toHaveTextContent("Planning the answer");
});

test("reasoning without a section title reads Thinking, then Thought", () => {
  renderReasoning("The user wants a list.\nI should check.", true);
  expect(screen.getByTestId("running")).toHaveTextContent("Thinking");
  expect(screen.getByTestId("done")).toHaveTextContent("Thought");
  expect(screen.getByTestId("body")).toHaveTextContent("I should check.");
});

test.each(["", "\n\n", "**Planning the answer**"])(
  "reasoning %j has no body to open",
  (text) => {
    renderReasoning(text, true);
    expect(screen.getByTestId("body")).toBeEmptyDOMElement();
  }
);

test("an opening title moves out of the body", () => {
  renderReasoning("## Planning the answer\n\nI will list the steps.", true);
  expect(screen.getByTestId("done")).toHaveTextContent("Planning the answer");
  expect(screen.getByTestId("body")).toHaveTextContent(
    /^I will list the steps\.$/
  );
});

describe("reasoningPreview", () => {
  it("does not read a comment in a code block as a title", () => {
    const text =
      "**Writing the script**\n\n```python\n# add the totals\nprint(1)\n```\n\nDone.";
    expect(reasoningPreview(text)).toBe("Writing the script");
    // A block that is still open while the text streams.
    expect(reasoningPreview("Plan:\n\n```bash\n# install\nnpm i\n")).toBe("");
  });

  it("does not read bold text that opens a sentence as a title", () => {
    expect(reasoningPreview("**Note:** the user wants a list.\n")).toBe("");
    expect(reasoningPreview("**Planning the answer**  \nText")).toBe(
      "Planning the answer"
    );
  });

  it("waits for the line to close before reading bold text as a title", () => {
    expect(reasoningPreview("**Note:**")).toBe("");
    expect(reasoningPreview("**Planning the answer**", true)).toBe(
      "Planning the answer"
    );
  });

  it("closes a code block only on a fence that matches its opening one", () => {
    const nested = "## Real\n````md\n```\n# not a title\n```\n````\n";
    expect(reasoningPreview(nested)).toBe("Real");
    const mixed = "## Real\n```\n~~~\n```\n# Outside\n";
    expect(reasoningPreview(mixed)).toBe("Outside");
    // A fence with text after it is content of the open block.
    const example = "## Real\n```md\n```python\n# a comment\n";
    expect(reasoningPreview(example)).toBe("Real");
  });

  it("finds a late title in a very long text", () => {
    const filler = "A line of reasoning.\n".repeat(20000);
    expect(reasoningPreview(`**First**\n${filler}**Last**\n${filler}`)).toBe(
      "Last"
    );
  });
});

describe("reasoningBody", () => {
  it("keeps the whole text when the title is not its first line", () => {
    expect(reasoningBody(TWO_SECTIONS)).toBe(TWO_SECTIONS);
    expect(reasoningBody("No title here.")).toBe("No title here.");
  });

  it("drops an opening title line", () => {
    expect(reasoningBody("\n**Planning**\n\nI will list.")).toBe(
      "I will list."
    );
  });
});
