import { act, render, screen } from "@tests/setup/test-utils";
import { toPlainString } from "@opal/components/text/InlineMarkdown";
import {
  type Packet,
  PacketType,
  type ToolQuestionResolved,
} from "@/app/app/services/streamingModels";
import { useToolRequestUi } from "@/lib/chat/toolApprovals";
import { RenderType } from "@/lib/timeline/chat/message/messageComponents/types";
import { findRenderer } from "@/lib/timeline/chat/message/messageComponents/renderMessageComponent";
import {
  ConnectorToolRenderer,
  IntegrationConnectedRenderer,
} from "@/lib/timeline/chat/renderers/connectors/ConnectorToolRenderer";
import type { JsonValue } from "@/lib/json";

const placement = { turn_index: 0, tab_index: 0 };

function call(toolName: string, data: JsonValue, offerIds: string[] = []) {
  const packets: Packet[] = [
    {
      placement,
      obj: {
        type: PacketType.CUSTOM_TOOL_START,
        tool_name: toolName,
        display_name: toolName,
      },
    },
    {
      placement,
      obj: {
        type: PacketType.CUSTOM_TOOL_DELTA,
        tool_name: toolName,
        response_type:
          offerIds.length > 0 ? "connection_offer" : ("json" as const),
        data,
      },
    },
    ...offerIds.map(
      (id): Packet => ({
        placement,
        obj: {
          type: PacketType.TOOL_QUESTION_REQUEST,
          question_request_id: id,
          tool_call_id: "call-1",
          agent_name: null,
          questions: [
            {
              id: "connect",
              header: "Connect",
              question: "Connect Linear?",
              options: [
                { label: "Connect", description: "" },
                { label: "Not now", description: "" },
              ],
              multi_select: false,
              connect: {
                integration_id: 4,
                catalog_key: null,
                name: "Linear",
                needs_admin: false,
                scopes: [],
              },
            },
          ],
        },
      })
    ),
    { placement, obj: { type: PacketType.SECTION_END } },
  ];
  return packets;
}

function answered(id: string, label: string): Packet {
  const obj: ToolQuestionResolved = {
    type: "tool_question_resolved",
    question_request_id: id,
    outcome: "answered",
    answered_via: "card",
    answers: [{ question_id: "connect", option_labels: [label] }],
  };
  return { placement, obj };
}

function renderStep(
  packets: Packet[],
  Renderer:
    | typeof ConnectorToolRenderer
    | typeof IntegrationConnectedRenderer = ConnectorToolRenderer
) {
  return render(
    <Renderer
      packets={packets as never}
      nestedCalls={[]}
      state={{}}
      onComplete={() => {}}
      renderType={RenderType.FULL}
      animate={false}
      stopPacketSeen={false}
    >
      {(results) => (
        <ol>
          {results.map((result, index) => (
            <li key={index} data-testid="step">
              <span data-testid="title">
                {toPlainString(result.doneStatus ?? result.status ?? "")}
              </span>
              {result.content}
            </li>
          ))}
        </ol>
      )}
    </Renderer>
  );
}

function titles(): string[] {
  return screen.getAllByTestId("title").map((title) => title.textContent ?? "");
}

const OFFER = {
  apps: [
    {
      id: "integration:4",
      name: "Linear",
      state: "not_connected",
      integration_id: 4,
      catalog_key: null,
    },
  ],
  scopes: [],
  question_request_ids: ["c"],
};

beforeEach(() =>
  useToolRequestUi.setState({
    localStatuses: new Map(),
    localAnswers: new Map(),
  })
);

test.each([
  "search_plugins",
  "SearchMcpRegistry",
  "suggest_plugins",
  "SuggestConnectors",
  "request_connector_auth",
])("routes %s to the connector step", (toolName) => {
  expect(findRenderer({ packets: call(toolName, {}) })).toBe(
    ConnectorToolRenderer
  );
});

test("a search names its step and lists the apps it found", () => {
  renderStep(
    call("SearchMcpRegistry", {
      results: [
        {
          directoryUuid: "catalog:slack",
          name: "Slack",
          installState: "not_set_up",
        },
        {
          directoryUuid: "integration:4",
          name: "Linear",
          installState: "connected",
        },
      ],
    })
  );
  expect(titles()).toEqual(["Searched apps"]);
  expect(screen.getByText("Slack")).toBeVisible();
  expect(screen.getByText("Not set up")).toBeVisible();
  expect(screen.getByText("Connected")).toBeVisible();
  expect(screen.queryByText(/directoryUuid/)).not.toBeInTheDocument();
});

test("a search with no match says so", () => {
  renderStep(call("search_plugins", { plugins: [] }));
  expect(screen.getByText("No apps match.")).toBeVisible();
});

test("an open offer shows only its step, named after the apps", () => {
  renderStep(call("suggest_plugins", OFFER, ["c"]));
  expect(titles()).toEqual(["Suggested Linear"]);
});

test("a sign-in request names the app", () => {
  renderStep(call("request_connector_auth", OFFER, ["c"]));
  expect(titles()).toEqual(["Asked you to sign in to Linear"]);
});

test("Not now on an offer adds a line at the offer, saved or answered here", () => {
  const view = renderStep([
    ...call("SuggestConnectors", OFFER, ["c"]),
    answered("c", "Not now"),
  ]);
  expect(titles()).toEqual(["Suggested Linear", "Didn't connect Linear"]);
  view.unmount();

  renderStep(call("SuggestConnectors", OFFER, ["c"]));
  expect(titles()).toEqual(["Suggested Linear"]);
  act(() =>
    useToolRequestUi.getState().recordAnswer("c", {
      kind: "answered",
      answers: [{ question_id: "connect", option_labels: ["Not now"] }],
      message: null,
    })
  );
  expect(titles()).toEqual(["Suggested Linear", "Didn't connect Linear"]);
});

test("Connect on an offer adds no line at the offer", () => {
  renderStep([
    ...call("SuggestConnectors", OFFER, ["c"]),
    answered("c", "Connect"),
  ]);
  expect(titles()).toEqual(["Suggested Linear"]);
});

test("a refused call says so and shows why", () => {
  renderStep(call("suggest_plugins", { error: "No app has the id x." }));
  expect(titles()).toEqual(["Could not suggest apps"]);
  expect(screen.getByText("No app has the id x.")).toBeVisible();
});

test("a connection that a step read shows as Connected <App>", () => {
  const packets: Packet[] = [
    {
      placement,
      obj: {
        type: PacketType.INTEGRATION_CONNECTED,
        id: "connection:4:abc",
        integration_id: 4,
        name: "Linear",
      },
    },
  ];
  expect(findRenderer({ packets })).toBe(IntegrationConnectedRenderer);
  renderStep(packets, IntegrationConnectedRenderer);
  expect(titles()).toEqual(["Connected Linear"]);
});
