import {
  render,
  screen,
  waitForHighlightedCode,
} from "@tests/setup/test-utils";
import { toPlainString } from "@opal/components/text/InlineMarkdown";
import {
  type CustomToolPacket,
  CUSTOM_TOOL_ERROR_RESPONSE_TYPE,
  PacketType,
} from "@/app/app/services/streamingModels";
import { RenderType } from "@/lib/timeline/chat/message/messageComponents/types";
import { findRenderer } from "@/lib/timeline/chat/message/messageComponents/renderMessageComponent";
import CustomToolRenderer from "@/lib/timeline/chat/message/messageComponents/renderers/CustomToolRenderer";
import { STEP_ICONS } from "@/lib/timeline/icons";
import {
  SkillToolRenderer,
  isSkillListCall,
} from "@/lib/timeline/chat/renderers/skill/SkillToolRenderer";

const placement = { turn_index: 0, tab_index: 0 };

type End = "running" | "done" | "error" | "toolError" | "rejected";

function call(
  toolName: string,
  args: Record<string, unknown> | null,
  end: End,
  result?: string
): CustomToolPacket[] {
  const packets: CustomToolPacket[] = [
    {
      placement,
      obj: {
        type: PacketType.CUSTOM_TOOL_START,
        tool_name: toolName,
        display_name: "Read skill",
      },
    },
  ];
  if (args)
    packets.push({
      placement,
      obj: {
        type: PacketType.CUSTOM_TOOL_ARGS,
        tool_name: toolName,
        tool_args: args,
      },
    });
  if (result !== undefined)
    packets.push({
      placement,
      obj: {
        type: PacketType.CUSTOM_TOOL_DELTA,
        tool_name: toolName,
        response_type: "text",
        data: result,
      },
    });
  if (end === "toolError")
    packets.push({
      placement,
      obj: {
        type: PacketType.CUSTOM_TOOL_DELTA,
        tool_name: toolName,
        response_type: "json",
        error: {
          is_auth_error: false,
          is_unreachable: false,
          status_code: 500,
          message: "Unknown skill",
        },
      },
    });
  if (end === "rejected")
    packets.push({
      placement,
      obj: {
        type: PacketType.CUSTOM_TOOL_DELTA,
        tool_name: toolName,
        response_type: CUSTOM_TOOL_ERROR_RESPONSE_TYPE,
      },
    });
  if (end === "error")
    packets.push({ placement, obj: { type: PacketType.ERROR } });
  if (end !== "running")
    packets.push({ placement, obj: { type: PacketType.SECTION_END } });
  return packets;
}

function renderStep(packets: CustomToolPacket[]) {
  const onComplete = jest.fn();
  render(
    <SkillToolRenderer
      packets={packets}
      nestedCalls={[]}
      state={{}}
      onComplete={onComplete}
      renderType={RenderType.FULL}
      animate={false}
      stopPacketSeen={false}
    >
      {(results) => (
        <div>
          {results.map((result, index) => (
            <div key={index}>
              <span data-testid="icon">
                {String(result.icon === STEP_ICONS.skill)}
              </span>
              <span data-testid="status">
                {toPlainString(result.status ?? "")}
              </span>
              <span data-testid="done">
                {toPlainString(result.doneStatus ?? "")}
              </span>
              <span data-testid="body">{String(result.content !== null)}</span>
              <div data-testid="content">{result.content}</div>
            </div>
          ))}
        </div>
      )}
    </SkillToolRenderer>
  );
  return onComplete;
}

test.each([
  ["skills_read", { name: "pptx" }],
  ["skill", { skill: "pptx" }],
  ["skills_list", {}],
  ["skill_files", { path: "" }],
  ["skill_files", { path: "standup/SKILL.md" }],
])(
  "routes %s to the skill step, not the generic tool step",
  (toolName, args) => {
    expect(findRenderer({ packets: call(toolName, args, "done") })).toBe(
      SkillToolRenderer
    );
  }
);

test("a custom tool keeps the generic tool step", () => {
  expect(findRenderer({ packets: call("get_meta_data", {}, "done") })).toBe(
    CustomToolRenderer
  );
});

test("a running read names the skill and is not complete", () => {
  const onComplete = renderStep(
    call("skills_read", { name: "pptx" }, "running")
  );
  expect(screen.getByTestId("icon")).toHaveTextContent("true");
  expect(screen.getByTestId("status")).toHaveTextContent("Reading skill pptx");
  expect(onComplete).not.toHaveBeenCalled();
});

test.each([
  ["skills_read", { name: "pptx" }, "Read skill pptx"],
  ["skill", { skill: "pptx" }, "Read skill pptx"],
  ["load_skill", { name: "pptx" }, "Loaded skill pptx"],
  ["skills_list", { offset: 0 }, "Listed skills"],
  ["skill_files", { path: "", offset: 0 }, "Listed skills you can edit"],
  ["skill_files", { path: "standup/SKILL.md" }, "Read standup/SKILL.md"],
])(
  "a finished %s call has its own title and no body without a result",
  (toolName, args, title) => {
    const onComplete = renderStep(call(toolName, args, "done"));
    expect(screen.getByTestId("done")).toHaveTextContent(title);
    expect(screen.getByTestId("body")).toHaveTextContent("false");
    expect(onComplete).toHaveBeenCalled();
  }
);

test("a call that never ended has no done title", () => {
  renderStep(call("skills_read", { name: "pptx" }, "running"));
  expect(screen.getByTestId("done")).toBeEmptyDOMElement();
});

test("a running load names the skill", () => {
  renderStep(call("load_skill", { name: "pptx" }, "running"));
  expect(screen.getByTestId("status")).toHaveTextContent("Loading skill pptx");
});

test.each([
  ["error", "skills_read", "Could not read skill pptx"],
  ["toolError", "load_skill", "Could not load skill pptx"],
  ["rejected", "skills_read", "Could not read skill pptx"],
] as const)("a failed call (%s) says so", (end, toolName, title) => {
  renderStep(call(toolName, { name: "pptx" }, end));
  expect(screen.getByTestId("done")).toHaveTextContent(title);
});

test("a call without a skill name falls back to the plain verb", () => {
  renderStep(call("load_skill", null, "done"));
  expect(screen.getByTestId("status")).toHaveTextContent(/^Loading skill$/);
  expect(screen.getByTestId("done")).toHaveTextContent(/^Loaded skill$/);
});

test("only a skill_files call without a path is a list", () => {
  expect(isSkillListCall(call("skill_files", { path: " " }, "done"))).toBe(
    true
  );
  expect(
    isSkillListCall(call("skill_files", { path: "standup" }, "done"))
  ).toBe(false);
});

const SKILL_LIST =
  "Skills you can edit (folder, owner: description):\n- standup/ (yours): Standups.";
const SKILL_MD = "---\nname: standup\n---\n\nKeep it short.";

test.each([
  ["skill_files", { path: "" }, SKILL_LIST],
  [
    "skill_files",
    { path: "standup/" },
    "Files of skill standup:\n- standup/SKILL.md",
  ],
  ["skills_list", {}, "- standup: Standups."],
])("a %s list opens to what it listed, whole", (toolName, args, result) => {
  renderStep(call(toolName, args, "done", result));
  expect(screen.getByTestId("body")).toHaveTextContent("true");
  const content = screen.getByTestId("content");
  for (const line of result.split("\n"))
    expect(content).toHaveTextContent(line);
  expect(content).not.toHaveTextContent("SKILL.md\u2026");
});

test.each([
  ["skill_files", { path: "standup/SKILL.md" }, "standup/SKILL.md"],
  ["skills_read", { name: "standup" }, "standup/SKILL.md"],
  ["skill", { skill: "standup" }, "standup/SKILL.md"],
])(
  "a %s read opens to the file under its path",
  async (toolName, args, path) => {
    renderStep(call(toolName, args, "done", SKILL_MD));
    await waitForHighlightedCode("markdown");
    const content = screen.getByTestId("content");
    expect(content).toHaveTextContent(path);
    expect(content).toHaveTextContent("Keep it short.");
  }
);

test.each(["toolError", "rejected", "error"] as const)(
  "a failed call (%s) opens to nothing, even after a result",
  (end) => {
    renderStep(call("skills_read", { name: "standup" }, end, SKILL_MD));
    expect(screen.getByTestId("body")).toHaveTextContent("false");
  }
);
