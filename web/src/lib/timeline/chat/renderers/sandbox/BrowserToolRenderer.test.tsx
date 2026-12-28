import { render, screen } from "@tests/setup/test-utils";
import {
  resolveStr,
  toPlainString,
} from "@opal/components/text/InlineMarkdown";
import {
  SvgBrowserFile,
  SvgEarth,
  SvgKeyboard,
  SvgMousePointer,
} from "@opal/icons";
import {
  type CustomToolPacket,
  PacketType,
} from "@/app/app/services/streamingModels";
import { RenderType } from "@/lib/timeline/chat/message/messageComponents/types";
import { findRenderer } from "@/lib/timeline/chat/message/messageComponents/renderMessageComponent";
import { BrowserToolRenderer } from "@/lib/timeline/chat/renderers/sandbox/BrowserToolRenderer";
import CustomToolRenderer from "@/lib/timeline/chat/message/messageComponents/renderers/CustomToolRenderer";

const placement = { turn_index: 0, tab_index: 0 };

function packets(
  toolName: string,
  toolArgs: Record<string, unknown>,
  done: boolean
): CustomToolPacket[] {
  const start: CustomToolPacket[] = [
    {
      placement,
      obj: {
        type: PacketType.CUSTOM_TOOL_START,
        tool_name: toolName,
        display_name: "Open Page",
      },
    },
    {
      placement,
      obj: {
        type: PacketType.CUSTOM_TOOL_ARGS,
        tool_name: toolName,
        tool_args: toolArgs,
      },
    },
  ];
  return done
    ? [...start, { placement, obj: { type: PacketType.SECTION_END } }]
    : start;
}

function renderStatus(toolPackets: CustomToolPacket[], stopPacketSeen = false) {
  render(
    <BrowserToolRenderer
      packets={toolPackets}
      nestedCalls={[]}
      state={{}}
      onComplete={jest.fn()}
      renderType={RenderType.FULL}
      animate={false}
      stopPacketSeen={stopPacketSeen}
    >
      {(results) => (
        <div>
          {results.map((result, index) => (
            <div key={index}>
              <span>{toPlainString(result.status ?? "")}</span>
              {result.content}
            </div>
          ))}
        </div>
      )}
    </BrowserToolRenderer>
  );
}

test("browser tool calls get the browser renderer, not the custom tool one", () => {
  const group = { packets: packets("browser_open", {}, false) };
  expect(findRenderer(group as never)).toBe(BrowserToolRenderer);
  const custom = { packets: packets("get_meta_data", {}, false) };
  expect(findRenderer(custom as never)).toBe(CustomToolRenderer);
});

test("opening a page names the page without its scheme or query", () => {
  renderStatus(
    packets("browser_open", { url: "https://www.example.com/docs/?q=1" }, false)
  );
  expect(screen.getByText("Opening example.com/docs")).toBeInTheDocument();
  expect(screen.queryByText(/https:|q=1/)).not.toBeInTheDocument();
});

test("a done navigation and a page read say what they did", () => {
  renderStatus(packets("browser_navigate", { history: "back" }, true));
  expect(screen.getByText("Went back")).toBeInTheDocument();
  renderStatus(packets("browser_snapshot", {}, true));
  expect(screen.getByText("Read the page")).toBeInTheDocument();
});

function withResult(
  toolName: string,
  toolArgs: Record<string, unknown>,
  data: string
): CustomToolPacket[] {
  return [
    ...packets(toolName, toolArgs, false),
    {
      placement,
      obj: {
        type: PacketType.CUSTOM_TOOL_DELTA,
        tool_name: toolName,
        response_type: "text",
        data,
      },
    },
    { placement, obj: { type: PacketType.SECTION_END } },
  ];
}

const TAB =
  '"tab":{"id":"t1","url":"https://example.com/","title":"Example Domain"}';

test("a page action shows its title alone, not its arguments or the tab", () => {
  renderStatus(
    withResult("browser_act", { action: "click", ref: "e12" }, `{${TAB}}`)
  );
  expect(screen.getByText("Clicked an element")).toBeInTheDocument();
  expect(screen.queryByText("click")).not.toBeInTheDocument();
  expect(screen.queryByText(/Example Domain/)).not.toBeInTheDocument();
});

test("a page read hides the element tree", () => {
  renderStatus(
    withResult("browser_snapshot", {}, `{${TAB}}\n- link "More" [ref=e13]`)
  );
  expect(screen.getByText("Read the page")).toBeInTheDocument();
  expect(screen.queryByText(/ref=e13/)).not.toBeInTheDocument();
});

test("a page script shows what it returned as plain lines", () => {
  renderStatus(
    withResult(
      "browser_evaluate",
      { description: "Read the links", expression: "links()" },
      `{${TAB},"value":{"count":2,"links":["Website","Discord"]}}`
    )
  );
  expect(screen.getByText("Read the links")).toBeInTheDocument();
  expect(screen.getByText(/count: 2/)).toBeInTheDocument();
  expect(screen.getByText(/Website/)).toBeInTheDocument();
  expect(screen.queryByText(/[{}[\]"]/)).not.toBeInTheDocument();
  expect(screen.queryByText("links()")).not.toBeInTheDocument();
});

test("a script result that is already an object hides the tab", () => {
  const result: CustomToolPacket[] = [
    ...packets("browser_evaluate", { expression: "count()" }, false),
    {
      placement,
      obj: {
        type: PacketType.CUSTOM_TOOL_DELTA,
        tool_name: "browser_evaluate",
        response_type: "json",
        data: { tab: { id: "t1", title: "Example Domain" }, value: 3 },
      },
    },
    { placement, obj: { type: PacketType.SECTION_END } },
  ];
  renderStatus(result);
  expect(screen.getByText("3")).toBeInTheDocument();
  expect(screen.queryByText(/Example Domain/)).not.toBeInTheDocument();
});

test("a bare host is named the same way, for open and for navigate", () => {
  renderStatus(packets("browser_open", { url: "example.com/docs/?q=1" }, true));
  expect(screen.getByText("Opened example.com/docs")).toBeInTheDocument();
  renderStatus(
    packets("browser_navigate", { url: "example.com/pricing/?q=1" }, true)
  );
  expect(screen.getByText("Went to example.com/pricing")).toBeInTheDocument();
  expect(screen.queryByText(/q=1/)).not.toBeInTheDocument();
});

test("a script that returned null says so", () => {
  renderStatus(
    withResult(
      "browser_evaluate",
      { expression: "find()" },
      `{${TAB},"value":null}`
    )
  );
  expect(screen.getByText("null")).toBeInTheDocument();
  renderStatus(
    withResult(
      "browser_evaluate",
      { expression: "all()" },
      `{${TAB},"value":[null,"found"]}`
    )
  );
  expect(screen.getByText(/null\s+found/)).toBeInTheDocument();
});

test.each(["[]", "{}", '""'])(
  "a script that returned the empty value %s says so",
  (value) => {
    renderStatus(
      withResult(
        "browser_evaluate",
        { expression: "find()" },
        `{${TAB},"value":${value}}`
      )
    );
    expect(screen.getByText("Empty result")).toBeInTheDocument();
  }
);

test("a script call with no value has no body", () => {
  renderStatus(
    withResult("browser_evaluate", { expression: "run()" }, `{${TAB}}`)
  );
  expect(screen.queryByText("Empty result")).not.toBeInTheDocument();
});

const described = { description: "Read the links", expression: "links()" };

test("a running page script already shows its description", () => {
  renderStatus(packets("browser_evaluate", described, false));
  expect(screen.getByText("Read the links")).toBeInTheDocument();
});

test("a failed or canceled page script says so, not its description", () => {
  renderStatus([
    ...packets("browser_evaluate", described, false),
    {
      placement,
      obj: {
        type: PacketType.CUSTOM_TOOL_DELTA,
        tool_name: "browser_evaluate",
        response_type: "error",
        error: {
          is_auth_error: false,
          is_unreachable: false,
          status_code: null,
          message: "links is not defined",
        },
      },
    },
    { placement, obj: { type: PacketType.SECTION_END } },
  ]);
  expect(screen.getByText("The page script failed")).toBeInTheDocument();
  expect(screen.getByText("links is not defined")).toBeInTheDocument();

  renderStatus(packets("browser_evaluate", described, false), true);
  expect(screen.getByText("Canceled")).toBeInTheDocument();
  expect(screen.queryByText("Read the links")).not.toBeInTheDocument();
});

test("a page script from before descriptions keeps the generic title", () => {
  renderStatus(packets("browser_evaluate", { expression: "links()" }, true));
  expect(screen.getByText("Ran a page script")).toBeInTheDocument();
  renderStatus(
    packets("browser_evaluate", { description: "  ", expression: "x" }, false)
  );
  expect(screen.getByText("Running a page script")).toBeInTheDocument();
});

/** The text a title draws in bold, as a step row renders the title. */
function boldText(toolPackets: CustomToolPacket[]): string[] {
  const { container } = render(
    <BrowserToolRenderer
      packets={toolPackets}
      nestedCalls={[]}
      state={{}}
      onComplete={jest.fn()}
      renderType={RenderType.FULL}
      animate={false}
      stopPacketSeen={false}
    >
      {(results) => <div>{resolveStr(results[0]?.status ?? "")}</div>}
    </BrowserToolRenderer>
  );
  return Array.from(
    container.querySelectorAll("strong"),
    (strong) => strong.textContent ?? ""
  );
}

test("a title marks its page or key in bold, and typed text stays plain", () => {
  const url = "https://example.com/docs";
  expect(boldText(packets("browser_open", { url }, true))).toEqual([
    "example.com/docs",
  ]);
  expect(boldText(packets("browser_navigate", { url }, false))).toEqual([
    "example.com/docs",
  ]);
  expect(
    boldText(packets("browser_act", { action: "press", key: "Enter" }, true))
  ).toEqual(["Enter"]);
  expect(
    boldText(
      packets("browser_act", { action: "type", text: "a@example.com" }, true)
    )
  ).toEqual([]);
  expect(screen.queryByRole("link")).not.toBeInTheDocument();
});

test("typing and key presses name their text and key", () => {
  renderStatus(
    packets(
      "browser_act",
      { action: "type", ref: "e3", text: "onyx docs" },
      true
    )
  );
  expect(screen.getByText("Typed “onyx docs”")).toBeInTheDocument();
  renderStatus(
    packets("browser_act", { action: "press", key: "Enter" }, false)
  );
  expect(screen.getByText("Pressing Enter")).toBeInTheDocument();
});

test("each browser action gets its own icon", () => {
  const icons: Record<string, unknown> = {};
  const toolCalls: [string, string, Record<string, unknown>][] = [
    ["click", "browser_act", { action: "click", ref: "e1" }],
    ["scroll", "browser_act", { action: "scroll", delta_y: 400 }],
    ["type", "browser_act", { action: "type", text: "hi" }],
    ["upload", "browser_act", { action: "upload", paths: ["a.pdf"] }],
    ["open", "browser_open", { url: "https://onyx.app" }],
  ];
  for (const [label, toolName, args] of toolCalls) {
    render(
      <BrowserToolRenderer
        packets={packets(toolName, args, true)}
        nestedCalls={[]}
        state={{}}
        onComplete={jest.fn()}
        renderType={RenderType.FULL}
        animate={false}
        stopPacketSeen={false}
      >
        {(results) => {
          icons[label] = results[0]?.icon;
          return <></>;
        }}
      </BrowserToolRenderer>
    );
  }
  expect(icons.click).toBe(SvgMousePointer);
  expect(icons.scroll).toBe(SvgMousePointer);
  expect(icons.type).toBe(SvgKeyboard);
  expect(icons.upload).toBe(SvgBrowserFile);
  expect(icons.open).toBe(SvgEarth);
});
