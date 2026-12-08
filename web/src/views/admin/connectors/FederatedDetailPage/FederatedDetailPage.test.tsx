import { Suspense } from "react";
import { useSWRConfig } from "swr";
import {
  act,
  render,
  screen,
  setupUser,
  waitFor,
} from "@tests/setup/test-utils";
import EditFederatedConnectorPage from "@/views/admin/connectors/FederatedDetailPage";
import { SWR_KEYS } from "@/lib/swr-keys";

jest.mock("@opal/navigation", () => {
  const actual =
    jest.requireActual<typeof import("@opal/navigation")>("@opal/navigation");
  return {
    ...actual,
    useNavigation: () => ({ ...actual.useNavigation(), go: jest.fn() }),
  };
});

const CONNECTOR_URL = SWR_KEYS.federatedConnector("7");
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

let swrMutate: ReturnType<typeof useSWRConfig>["mutate"] | null = null;

function CaptureMutate() {
  swrMutate = useSWRConfig().mutate;
  return null;
}

function Page({ show = true }: { show?: boolean }) {
  return (
    <>
      <CaptureMutate />
      {show && (
        <Suspense fallback={null}>
          <EditFederatedConnectorPage params={PARAMS} />
        </Suspense>
      )}
    </>
  );
}

async function renderPage(
  swrConfig: Record<string, unknown> = {}
): Promise<ReturnType<typeof render>> {
  let result: ReturnType<typeof render> | null = null;
  await act(async () => {
    result = render(<Page />, { swrConfig });
  });
  if (!result) throw new Error("render did not run");
  return result;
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
    const { rerender } = await renderPage();
    await screen.findByRole("checkbox");
    expect(includeDmsCheckbox()).not.toBeChecked();

    await user.click(includeDmsCheckbox());
    await user.click(screen.getByRole("button", { name: "Update" }));
    await waitFor(() => expect(server.config.include_dms).toBe(true));
    await waitFor(() => expect(connectorGets).toBe(2));

    rerender(<Page show={false} />);
    // A failed refetch on reopen keeps the cached values in place.
    server.failConnectorGet = true;
    rerender(<Page />);
    await screen.findByRole("checkbox");
    expect(includeDmsCheckbox()).toBeChecked();
  });

  test("a failed background refetch keeps the open form", async () => {
    const user = setupUser();
    await renderPage();
    await screen.findByRole("checkbox");
    await user.click(includeDmsCheckbox());

    server.failConnectorGet = true;
    await act(async () => {
      await swrMutate?.(CONNECTOR_URL);
    });

    expect(includeDmsCheckbox()).toBeChecked();
    expect(screen.queryByText(/Failed to fetch connector/)).toBeNull();
  });

  test("window focus does not refetch the connector", async () => {
    // -1: a focus in the same millisecond as the mount still counts.
    await renderPage({ focusThrottleInterval: -1 });
    await screen.findByRole("checkbox");
    const gets = connectorGets;
    const configGets = configSchemaGets;

    await act(async () => {
      window.dispatchEvent(new Event("focus"));
    });
    // The form's own configuration schema still refetches on focus.
    await waitFor(() => expect(configSchemaGets).toBe(configGets + 1));

    expect(connectorGets).toBe(gets);
  });
});
