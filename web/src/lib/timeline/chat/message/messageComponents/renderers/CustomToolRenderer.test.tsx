import type { CustomToolErrorInfo } from "@onyx-ai/shared/api";
import { render, screen } from "@tests/setup/test-utils";
import { toPlainString } from "@opal/components/text/InlineMarkdown";
import {
  CustomToolPacket,
  CUSTOM_TOOL_ERROR_RESPONSE_TYPE,
  PacketType,
} from "@/app/app/services/streamingModels";
import { STEP_ICONS } from "@/lib/timeline/icons";
import { RenderType } from "@/lib/timeline/chat/message/messageComponents/types";
import { CustomToolRenderer } from "@/lib/timeline/chat/message/messageComponents/renderers/CustomToolRenderer";
import { useCodeHighlighter } from "@/lib/codeHighlight/hooks";

const mockIntegration: {
  current: { name: string } | null;
} = {
  current: null,
};

jest.mock("@/lib/codeHighlight/hooks", () => {
  const actual = jest.requireActual<typeof import("@/lib/codeHighlight/hooks")>(
    "@/lib/codeHighlight/hooks"
  );
  return { ...actual, useCodeHighlighter: jest.fn(actual.useCodeHighlighter) };
});

jest.mock("@/lib/integrations/hooks", () => ({
  useToolIntegration: () => ({
    integrationId: mockIntegration.current ? 4 : null,
    integration: mockIntegration.current,
  }),
}));

const placement = { turn_index: 0, tab_index: 0 };

function packets(
  error: CustomToolErrorInfo | null,
  toolName = "get_meta_data",
  displayName = "get_meta_data",
  responseType = "text"
): CustomToolPacket[] {
  return [
    {
      placement,
      obj: {
        type: PacketType.CUSTOM_TOOL_START,
        tool_name: toolName,
        display_name: displayName,
      },
    },
    {
      placement,
      obj: {
        type: PacketType.CUSTOM_TOOL_DELTA,
        tool_name: toolName,
        response_type: responseType,
        error,
      },
    },
    { placement, obj: { type: PacketType.SECTION_END } },
  ] as CustomToolPacket[];
}

function withData(
  responseType: string,
  data: Record<string, unknown>,
  integrationKind: "mcp" | "api" = "mcp"
): CustomToolPacket[] {
  return packets(null, "get_meta_data", "get_meta_data", responseType).map(
    (packet) =>
      packet.obj.type === PacketType.CUSTOM_TOOL_DELTA
        ? ({
            ...packet,
            obj: { ...packet.obj, data, integration_kind: integrationKind },
          } as CustomToolPacket)
        : packet
  );
}

function renderStatus(
  error: CustomToolErrorInfo | null,
  toolName?: string,
  displayName?: string,
  responseType?: string
) {
  renderPackets(packets(error, toolName, displayName, responseType));
}

function renderPackets(toolPackets: CustomToolPacket[]) {
  render(
    <CustomToolRenderer
      packets={toolPackets}
      nestedCalls={[]}
      state={{}}
      onComplete={jest.fn()}
      renderType={RenderType.FULL}
      animate={false}
      stopPacketSeen
    >
      {(results) => (
        <div>
          {results.map((result, index) => (
            <div
              key={index}
              data-surface={result.surfaceBackground}
              data-collapsible={String(result.supportsCollapsible)}
            >
              {toPlainString(result.doneStatus ?? result.status ?? "")}
              {result.content}
            </div>
          ))}
        </div>
      )}
    </CustomToolRenderer>
  );
}

function stepIcon(): unknown {
  let icon: unknown = null;
  render(
    <CustomToolRenderer
      packets={packets(null)}
      nestedCalls={[]}
      state={{}}
      onComplete={jest.fn()}
      renderType={RenderType.FULL}
      animate={false}
      stopPacketSeen={false}
    >
      {(results) => {
        icon = results[0]?.icon;
        return <></>;
      }}
    </CustomToolRenderer>
  );
  return icon;
}

describe("CustomToolRenderer", () => {
  test.each([
    ["library_manage_library", "Manage Published Files"],
    ["artifact", "Published Files"],
  ])(
    "a %s call that saved a chat file says it saved the file to the Library",
    (toolName, displayName) => {
      const result = JSON.stringify({
        results: [
          {
            operation: "save_to_library",
            ok: true,
            library_file_id: "7a3c9e1b-4d2f-4b8a-9c6e-2f1a0b9c8d7e",
            file_name: "count_to_10 (2).py",
          },
        ],
      });
      renderPackets(
        packets(null, toolName, displayName).map((packet) =>
          packet.obj.type === PacketType.CUSTOM_TOOL_DELTA
            ? ({
                ...packet,
                obj: { ...packet.obj, data: result },
              } as CustomToolPacket)
            : packet
        )
      );

      expect(
        screen.getByText("Saved count_to_10 (2).py to the Library")
      ).toBeInTheDocument();
    }
  );

  test("a call whose save failed says only that the tool ran", () => {
    const result = JSON.stringify({
      results: [
        { operation: "rename", ok: true, file_name: "notes.md" },
        { operation: "save_to_library", ok: false, error: "Not found" },
      ],
    });
    renderPackets(
      packets(null, "library_manage_library", "Manage Published Files").map(
        (packet) =>
          packet.obj.type === PacketType.CUSTOM_TOOL_DELTA
            ? ({
                ...packet,
                obj: { ...packet.obj, data: result },
              } as CustomToolPacket)
            : packet
      )
    );

    expect(screen.queryByText(/to the Library/)).toBeNull();
    expect(
      screen.getByText("Executed Manage Published Files")
    ).toBeInTheDocument();
  });

  test.each([
    [null, "null"],
    ["", '""'],
  ])("shows a structured %p result as %s", (value, shown) => {
    renderPackets([
      {
        placement,
        obj: {
          type: PacketType.CUSTOM_TOOL_START,
          tool_name: "mcp__reports__lookup",
          display_name: "lookup",
        },
      },
      {
        placement,
        obj: {
          type: PacketType.CUSTOM_TOOL_DELTA,
          tool_name: "mcp__reports__lookup",
          integration_kind: "mcp",
          response_type: "json",
          data: { structured_content: value },
        },
      },
      { placement, obj: { type: PacketType.SECTION_END } },
    ] as CustomToolPacket[]);

    expect(screen.getByText(shown)).toBeInTheDocument();
  });

  test("shows the files of a result next to its data, with images inline", () => {
    renderPackets([
      {
        placement,
        obj: {
          type: PacketType.CUSTOM_TOOL_START,
          tool_name: "chart",
          display_name: "chart",
        },
      },
      {
        placement,
        obj: {
          type: PacketType.CUSTOM_TOOL_DELTA,
          tool_name: "chart",
          integration_kind: "mcp",
          response_type: "json",
          data: { tool_result: "Q2 sales" },
          file_ids: ["img-1", "pdf-1", "svg-1"],
          files: [
            { file_id: "img-1", name: "chart.png", mime_type: "image/png" },
            { file_id: "pdf-1", name: "q2.pdf", mime_type: "application/pdf" },
            { file_id: "svg-1", name: "logo.svg", mime_type: "image/svg+xml" },
          ],
        },
      },
      { placement, obj: { type: PacketType.SECTION_END } },
    ] as CustomToolPacket[]);

    expect(screen.getByText("Q2 sales")).toBeInTheDocument();
    expect(screen.getByText("q2.pdf")).toBeInTheDocument();
    expect(screen.getByRole("img", { name: "chart.png" })).toHaveAttribute(
      "src",
      expect.stringContaining("img-1")
    );
    expect(
      screen.queryByRole("img", { name: "q2.pdf" })
    ).not.toBeInTheDocument();
    // The file endpoint downloads an SVG, so it shows no preview.
    expect(
      screen.queryByRole("img", { name: "logo.svg" })
    ).not.toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "Open" })).toHaveLength(3);
  });

  test("puts the controls of a result's only file in the Response row", () => {
    renderPackets([
      {
        placement,
        obj: {
          type: PacketType.CUSTOM_TOOL_START,
          tool_name: "chart",
          display_name: "chart",
        },
      },
      {
        placement,
        obj: {
          type: PacketType.CUSTOM_TOOL_DELTA,
          tool_name: "chart",
          integration_kind: "mcp",
          response_type: "json",
          data: { tool_result: "Here is the chart." },
          file_ids: ["img-1"],
          files: [
            { file_id: "img-1", name: "chart.png", mime_type: "image/png" },
          ],
        },
      },
      { placement, obj: { type: PacketType.SECTION_END } },
    ] as CustomToolPacket[]);

    const header = screen
      .getByText("Response")
      .closest(".opal-code-panel-header");
    expect(header).toHaveTextContent("chart.png");
    const [open] = screen.getAllByRole("button", { name: "Open" });
    expect(header).toContainElement(open!);
    expect(header).toContainElement(
      screen.getByRole("button", { name: "Download" })
    );
    // Icon buttons: the labels are tooltips, not text in the row.
    expect(header).not.toHaveTextContent("Open");
    expect(screen.getAllByRole("button", { name: "Open" })).toHaveLength(1);
    expect(screen.getByRole("img", { name: "chart.png" })).toBeInTheDocument();
    expect(screen.getByText("Here is the chart.")).toBeInTheDocument();
  });

  test("cuts a long file name in the Response row and keeps its buttons", () => {
    const name = `${"quarterly-revenue-report-".repeat(6)}final.pdf`;
    renderPackets([
      {
        placement,
        obj: {
          type: PacketType.CUSTOM_TOOL_START,
          tool_name: "report",
          display_name: "report",
        },
      },
      {
        placement,
        obj: {
          type: PacketType.CUSTOM_TOOL_DELTA,
          tool_name: "report",
          integration_kind: "mcp",
          response_type: "json",
          data: { tool_result: "Here is the report." },
          file_ids: ["pdf-1"],
          files: [{ file_id: "pdf-1", name, mime_type: "application/pdf" }],
        },
      },
      { placement, obj: { type: PacketType.SECTION_END } },
    ] as CustomToolPacket[]);

    const label = screen.getByText(name);
    expect(label).toHaveClass("truncate");
    expect(label.parentElement).toHaveStyle({ width: "0rem" });
    expect(
      screen.getByRole("button", { name: "Open" }).parentElement
    ).toHaveClass("shrink-0");
    expect(
      screen.getByText("Response").closest(".opal-code-panel-title")
    ).not.toHaveClass("flex-1");
  });

  afterEach(() => {
    mockIntegration.current = null;
  });

  test("a call of an integration names it in the title, with no code span", () => {
    mockIntegration.current = { name: "Acme *Tracker*" };
    renderStatus(null);
    expect(
      screen.getByText("Executed get_meta_data in Acme *Tracker*")
    ).toBeInTheDocument();
  });

  test("an integration with a blank name keeps the tool's code span", () => {
    mockIntegration.current = { name: "  " };
    renderStatus(null);
    expect(screen.getByText("Executed get_meta_data")).toBeInTheDocument();
  });

  test("a response shows without the envelope the backend sends it in", () => {
    renderPackets(withData("json", { tool_result: { plan: "team" } }));
    expect(screen.getByText("plan:")).toBeInTheDocument();
    expect(screen.queryByText(/tool_result/)).not.toBeInTheDocument();
    // Fields show as a list, so no JSON highlighter loads.
    expect(useCodeHighlighter).not.toHaveBeenCalledWith("json");
  });

  test("an API tool's response keeps a field named like the envelope", () => {
    // The integration kind decides, not the tool name.
    renderPackets(withData("json", { tool_result: "kept" }, "api"));
    expect(screen.getByText("tool_result:")).toBeInTheDocument();
  });

  test("a title drops the bidi controls of its names", () => {
    mockIntegration.current = { name: "Acme\u202e" };
    renderStatus(null, "get", "get\u202e_meta");
    expect(screen.getByText("Executed get_meta in Acme")).toBeInTheDocument();
  });

  test("a tool's own error shows as plain text", () => {
    renderPackets(
      withData(CUSTOM_TOOL_ERROR_RESPONSE_TYPE, { error: "Issue 3 is locked" })
    );
    expect(screen.getByText("Issue 3 is locked")).toBeInTheDocument();
    expect(screen.queryByText("error:")).not.toBeInTheDocument();
  });

  test("a failed call keeps its saved files", () => {
    renderPackets(
      withData(CUSTOM_TOOL_ERROR_RESPONSE_TYPE, { error: "Partial chart" }).map(
        (packet) =>
          packet.obj.type === PacketType.CUSTOM_TOOL_DELTA
            ? ({
                ...packet,
                obj: {
                  ...packet.obj,
                  file_ids: ["pdf-1"],
                  files: [
                    {
                      file_id: "pdf-1",
                      name: "q2.pdf",
                      mime_type: "application/pdf",
                    },
                  ],
                },
              } as CustomToolPacket)
            : packet
      )
    );
    expect(screen.getByText("Partial chart")).toBeInTheDocument();
    expect(screen.getByText("q2.pdf")).toBeInTheDocument();
  });

  test("names the media that the backend did not save, not the saved ones", () => {
    renderPackets(
      withData("json", {
        tool_result: "Two charts.",
        media: [
          "image image/png saved as the file 'chart-1.png', which the user can open",
          "image image/png omitted: the server sent invalid base64",
        ],
      })
    );
    expect(screen.getByText("Two charts.")).toBeInTheDocument();
    expect(
      screen.getByText(
        "1 file was not saved: image image/png omitted: the server sent invalid base64"
      )
    ).toBeInTheDocument();
    expect(screen.queryByText(/chart-1\.png/)).not.toBeInTheDocument();
  });

  function connectPackets(labels: string[] | null): CustomToolPacket[] {
    const [start, , end] = packets(null, "mcp__App9__connect", "GitHub");
    const question = {
      placement,
      obj: {
        type: PacketType.TOOL_QUESTION_REQUEST,
        agent_name: null,
        question_request_id: "connect-1",
        tool_call_id: "call-1",
        questions: [
          {
            id: "connect",
            header: "Connect",
            question: "Connect GitHub to continue.",
            options: [],
            multi_select: false,
            connect: { integration_id: 9, name: "GitHub" },
          },
        ],
      },
    };
    const resolved = labels && {
      placement,
      obj: {
        type: PacketType.TOOL_QUESTION_RESOLVED,
        question_request_id: "connect-1",
        outcome: "answered",
        answered_via: "card",
        answers: [{ question_id: "connect", option_labels: labels }],
      },
    };
    return [start, question, ...(resolved ? [resolved, end] : [])].filter(
      Boolean
    ) as unknown as CustomToolPacket[];
  }

  test.each<[string, string[] | null, string]>([
    ["waits", null, "Waiting for you to connect GitHub"],
    ["connected", ["Connect"], "Connected GitHub"],
    ["did not connect", ["Not now"], "GitHub was not connected"],
  ])("a call whose user %s says so, with no body", (_, labels, title) => {
    renderPackets(connectPackets(labels));
    expect(screen.getByText(title)).toBeInTheDocument();
    expect(screen.queryByText(/Executed/)).not.toBeInTheDocument();
  });

  function formPackets(
    outcome: "answered" | "declined",
    answers: { question_id: string; value: string }[] | null
  ): CustomToolPacket[] {
    const [start, delta, end] = withData("json", { tool_result: "Booked" });
    return [
      start,
      {
        placement,
        obj: {
          type: PacketType.TOOL_QUESTION_REQUEST,
          agent_name: null,
          question_request_id: "form-1",
          tool_call_id: "call-1",
          elicitation: { server_name: "Calendar", message: "Book it" },
          questions: [
            {
              id: "start",
              header: "Start",
              question: "Meeting start",
              options: [],
              multi_select: false,
              input: { type: "string", format: "date-time" },
            },
          ],
        },
      },
      {
        placement,
        obj: {
          type: PacketType.TOOL_QUESTION_RESOLVED,
          question_request_id: "form-1",
          outcome,
          answered_via: answers ? "card" : null,
          answers: answers?.map((answer) => ({
            ...answer,
            option_labels: [],
            user_note: null,
          })),
        },
      },
      delta,
      end,
    ] as unknown as CustomToolPacket[];
  }

  // Jest runs in America/Los_Angeles, eight hours behind UTC in December.
  test("an MCP call shows its answered form with local times", () => {
    renderPackets(
      formPackets("answered", [
        { question_id: "start", value: "2026-12-10T22:30:45Z" },
      ])
    );

    expect(screen.getByText("Answered 1 question")).toBeInTheDocument();
    expect(screen.getByText("Meeting start")).toBeInTheDocument();
    expect(screen.getByText("2026-12-10 14:30")).toBeInTheDocument();
  });

  test("an MCP call shows its declined form", () => {
    renderPackets(formPackets("declined", null));

    expect(screen.getByText("Declined")).toBeInTheDocument();
    expect(screen.getByText("Meeting start")).toBeInTheDocument();
  });

  test("an MCP call shows how each of its forms ended", () => {
    const answered = formPackets("answered", [
      { question_id: "start", value: "2026-12-10T22:30:45Z" },
    ]);
    const declined = formPackets("declined", null).map((packet) =>
      "question_request_id" in packet.obj
        ? { ...packet, obj: { ...packet.obj, question_request_id: "form-2" } }
        : packet
    );
    renderPackets([
      ...answered.slice(0, 3),
      ...declined.slice(1, 3),
      ...answered.slice(3),
    ] as CustomToolPacket[]);

    expect(screen.getByText("Answered 1 question")).toBeInTheDocument();
    expect(screen.getByText("Declined")).toBeInTheDocument();
    expect(screen.getAllByText("Meeting start")).toHaveLength(2);
  });

  test("a call shows the tool icon, with or without an integration", () => {
    expect(stepIcon()).toBe(STEP_ICONS.tool);
    mockIntegration.current = { name: "Reports API" };
    expect(stepIcon()).toBe(STEP_ICONS.tool);
  });

  test("shows a blocked destination as blocked on the error surface", () => {
    const message =
      "The get_meta_data tool could not run because its destination is not allowed.";
    renderStatus({
      is_auth_error: false,
      is_unreachable: false,
      status_code: null,
      message,
    });

    expect(screen.getByText("get_meta_data was blocked")).toBeInTheDocument();
    expect(screen.queryByText(/completed/)).not.toBeInTheDocument();
    expect(screen.getByText(message)).toBeInTheDocument();
    expect(
      screen.getByText("get_meta_data was blocked").closest("[data-surface]")
    ).toHaveAttribute("data-surface", "error");
    expect(
      screen.getByText("get_meta_data was blocked").closest("[data-surface]")
    ).toHaveAttribute("data-collapsible", "false");
  });

  test("shows an unreachable server as unreachable, not blocked", () => {
    const message =
      "The get_meta_data tool could not reach its server (timed out).";
    renderStatus({
      is_auth_error: false,
      is_unreachable: true,
      status_code: null,
      message,
    });

    const status = screen.getByText("get_meta_data could not reach its server");
    expect(screen.queryByText(/was blocked/)).not.toBeInTheDocument();
    expect(screen.getByText(message)).toBeInTheDocument();
    expect(status.closest("[data-surface]")).toHaveAttribute(
      "data-surface",
      "error"
    );
  });

  test("shows a sign-in failure without a status code as failed, not blocked", () => {
    renderStatus({
      is_auth_error: true,
      is_unreachable: false,
      status_code: null,
      message: "Reconnect in Customize > Integrations.",
    });

    expect(screen.getByText("get_meta_data failed")).toBeInTheDocument();
    expect(screen.queryByText(/was blocked/)).not.toBeInTheDocument();
  });

  test("shows an HTTP failure with its status code", () => {
    renderStatus({
      is_auth_error: false,
      is_unreachable: false,
      status_code: 502,
      message: "Bad",
    });

    expect(screen.queryByText(/completed/)).not.toBeInTheDocument();
    expect(screen.queryByText(/was blocked/)).not.toBeInTheDocument();
    expect(screen.getByText(/502/)).toBeInTheDocument();
  });

  test("shows a call rejected without details as failed, not executed", () => {
    renderStatus(null, undefined, undefined, CUSTOM_TOOL_ERROR_RESPONSE_TYPE);

    expect(screen.getByText("get_meta_data failed")).toBeInTheDocument();
    expect(screen.queryByText(/Executed/)).not.toBeInTheDocument();
  });

  test.each([
    ["mcp__my__srv__create_issue", "create_issue"],
    [
      "mcp__a_very_long_server_name_for_the_issue_tracker_9f3a1c2b7d4e",
      "Create issue",
    ],
  ])("labels the call %s with its display name", (toolName, displayName) => {
    renderStatus(
      {
        is_auth_error: false,
        is_unreachable: true,
        status_code: null,
        message: "Timed out",
      },
      toolName,
      displayName
    );

    expect(
      screen.getByText(`${displayName} could not reach its server`)
    ).toBeInTheDocument();
    expect(screen.queryByText(new RegExp(toolName))).not.toBeInTheDocument();
  });

  test("a rejected request of a background agent leaves its starting call run", () => {
    renderPackets([
      {
        placement,
        obj: {
          type: PacketType.CUSTOM_TOOL_START,
          tool_name: "spawn_agent",
          display_name: "Start an agent",
        },
      },
      {
        placement,
        obj: {
          type: PacketType.TOOL_APPROVAL_REQUEST,
          approval_id: "a1",
          tool_call_id: "call-1",
          tool_name: "create_ticket",
          display_name: "Create a ticket",
          arguments: {},
          agent_name: "mailer",
        },
      },
      {
        placement,
        obj: {
          type: PacketType.TOOL_APPROVAL_RESOLVED,
          approval_id: "a1",
          outcome: "rejected",
        },
      },
      { placement, obj: { type: PacketType.SECTION_END } },
    ] as unknown as CustomToolPacket[]);

    expect(screen.queryByText(/was blocked/)).not.toBeInTheDocument();
    expect(screen.getByText(/Executed/)).toBeVisible();
  });
});
