import {
  act,
  render,
  screen,
  setupUser,
  waitFor,
} from "@tests/setup/test-utils";
import { Suspense } from "react";
import EditFederatedConnectorPage from "@/views/admin/connectors/FederatedDetailPage";

jest.mock("@opal/navigation", () => {
  const actual =
    jest.requireActual<typeof import("@opal/navigation")>("@opal/navigation");
  return {
    ...actual,
    useNavigation: () => ({ ...actual.useNavigation(), go: jest.fn() }),
  };
});

const CONNECTOR_URL = "/api/federated/7";
const PARAMS = Promise.resolve({ id: "7" });

interface ServerState {
  config: { include_dms: boolean };
  failConnectorGet: boolean;
}

let server: ServerState;
let connectorGets = 0;
let configSchemaGets = 0;

function jsonResponse(body: unknown, ok = true): Response {
  return {
    ok,
    status: ok ? 200 : 500,
    statusText: ok ? "OK" : "Server Error",
    json: async () => body,
  } as Response;
}

const fetchMock = jest.fn(
  async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const url = String(input);
    if (url === CONNECTOR_URL && init?.method === "PUT") {
      const body: { config: { include_dms: boolean } } = JSON.parse(
        String(init.body)
      );
      server.config = { include_dms: body.config.include_dms };
      return jsonResponse({});
    }
    if (url === CONNECTOR_URL) {
      connectorGets += 1;
      if (server.failConnectorGet) return jsonResponse({}, false);
      return jsonResponse({
        id: 7,
        source: "federated_slack",
        name: "Slack",
        credentials: {},
        config: server.config,
        oauth_token_exists: false,
        oauth_token_expires_at: null,
        document_sets: [],
      });
    }
    if (url.endsWith("/credentials/schema")) {
      return jsonResponse({
        credentials: {
          token: {
            type: "str",
            description: "Token",
            required: true,
            secret: true,
          },
        },
      });
    }
    if (url.endsWith("/configuration/schema")) {
      configSchemaGets += 1;
      return jsonResponse({
        configuration: {
          include_dms: {
            type: "bool",
            description: "Include DMs",
            required: false,
            default: false,
            secret: false,
          },
        },
      });
    }
    throw new Error(`Unexpected fetch ${url}`);
  }
);

function Page({ show = true }: { show?: boolean }) {
  // The page reads its route parameters with `use`, so it suspends first.
  return show ? (
    <Suspense>
      <EditFederatedConnectorPage params={PARAMS} />
    </Suspense>
  ) : null;
}

function includeDmsCheckbox(): HTMLElement {
  return screen.getByRole("checkbox");
}

describe("EditFederatedConnectorPage", () => {
  beforeEach(() => {
    server = { config: { include_dms: false }, failConnectorGet: false };
    connectorGets = 0;
    configSchemaGets = 0;
    global.fetch = fetchMock;
  });

  test("reopening the page after a save shows the saved values", async () => {
    const user = setupUser();
    const { rerender } = await act(async () => render(<Page />));
    await screen.findByRole("checkbox");
    expect(includeDmsCheckbox()).not.toBeChecked();

    await user.click(includeDmsCheckbox());
    await user.click(screen.getByRole("button", { name: "Update" }));
    await waitFor(() => expect(server.config.include_dms).toBe(true));

    rerender(<Page show={false} />);
    await act(async () => rerender(<Page />));
    await screen.findByRole("checkbox");
    expect(includeDmsCheckbox()).toBeChecked();
    expect(connectorGets).toBe(2);
  });

  test("shows the connector error when the lookup fails", async () => {
    server.failConnectorGet = true;
    const errorLog = jest.spyOn(console, "error").mockImplementation(() => {});
    try {
      await act(async () => render(<Page />));
      expect(
        await screen.findByText(/Failed to fetch connector/)
      ).toBeInTheDocument();
    } finally {
      errorLog.mockRestore();
    }
  });

  test("window focus does not refetch the connector or configuration schema", async () => {
    await act(async () => render(<Page />));
    await screen.findByRole("checkbox");
    const gets = connectorGets;
    const configGets = configSchemaGets;

    await act(async () => {
      window.dispatchEvent(new Event("focus"));
    });
    expect(configSchemaGets).toBe(configGets);
    expect(connectorGets).toBe(gets);
  });
});
