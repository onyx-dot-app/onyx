import useSWR from "swr";
import {
  act,
  deferred,
  render,
  screen,
  setupUser,
  waitFor,
} from "@tests/setup/test-utils";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
import { useExamples } from "@/lib/dev/hooks";
import { LocalIntegrations } from "./LocalIntegrations";

const url = SWR_KEYS.devIntegrations;
const provider = {
  name: "Atlas issues",
  url: "http://127.0.0.1:21000/atlas_issues/mcp",
  shape: "mcp_server",
};
const active = { running: true, registered: true, providers: [provider] };
const inactive = { running: false, registered: false, providers: [] };

function List() {
  const { data } = useSWR<string[]>(
    SWR_KEYS.integrations,
    errorHandlingFetcher
  );
  return <>{data?.join(", ")}</>;
}

afterEach(() => jest.restoreAllMocks());

it("launches and tears down services explicitly, refreshes integrations and copies provider URLs", async () => {
  const user = setupUser();
  const registered = jest.fn();
  let running = false;
  mockFetch({
    [url]: () => (running ? active : inactive),
    [SWR_KEYS.integrations]: () =>
      running ? ["Registered service"] : ["Empty workspace"],
    ["POST " + url + "/launch"]: () => {
      running = true;
      return active;
    },
    ["POST " + url + "/teardown"]: () => {
      running = false;
      return inactive;
    },
  });
  render(
    <>
      <List />
      <LocalIntegrations onRegistered={registered} />
    </>
  );
  await screen.findByText("Empty workspace");
  await user.click(
    await screen.findByRole("button", { name: "Launch local integrations" })
  );
  await screen.findByText("Registered service");
  expect(registered).toHaveBeenCalledTimes(1);
  await user.click(screen.getByRole("button", { name: "Provider URLs (1)" }));
  await user.click(
    await screen.findByRole("button", { name: "Copy URL for Atlas issues" })
  );
  expect(await navigator.clipboard.readText()).toBe(provider.url);
  await user.click(
    screen.getByRole("button", { name: "Tear down local integrations" })
  );
  await screen.findByText("Empty workspace");
  expect(screen.queryByText(provider.name)).not.toBeInTheDocument();
  expect(registered).toHaveBeenCalledTimes(1);
});

it("keeps service controls available if the workspace blocks registration", async () => {
  const user = setupUser();
  const registered = jest.fn();
  mockFetch({
    [url]: inactive,
    ["POST " + url + "/launch"]: { ...active, registered: false },
  });
  render(<LocalIntegrations onRegistered={registered} />);
  await user.click(
    await screen.findByRole("button", { name: "Launch local integrations" })
  );
  await screen.findByText(/Workspace policy blocks automatic registration/);
  expect(registered).not.toHaveBeenCalled();
  expect(
    screen.getByRole("button", { name: "Tear down local integrations" })
  ).toBeInTheDocument();
});

it.each([401, 403, 404])(
  "hides cached controls when status returns %i",
  async (status) => {
    const onError = jest.fn();
    mockFetch({ [url]: new Response(null, { status }) });
    const { container } = render(
      <LocalIntegrations onRegistered={jest.fn()} />,
      {
        swrConfig: { onError, fallback: { [url]: active } },
      }
    );
    await waitFor(() => expect(onError).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
  }
);

it("retains cached teardown and URL controls and retries a failed status refresh", async () => {
  const user = setupUser();
  const status = jest
    .fn()
    .mockReturnValueOnce(new Response(null, { status: 503 }))
    .mockReturnValue(inactive);
  mockFetch({ [url]: status });
  render(<LocalIntegrations onRegistered={jest.fn()} />, {
    swrConfig: { fallback: { [url]: active } },
  });
  const retry = await screen.findByRole("button", {
    name: "Retry status check",
  });
  expect(
    screen.getByRole("button", { name: "Tear down local integrations" })
  ).toBeEnabled();
  await user.click(screen.getByRole("button", { name: "Provider URLs (1)" }));
  await screen.findByRole("button", { name: "Copy URL for Atlas issues" });
  await user.click(retry);
  await screen.findByRole("button", { name: "Launch local integrations" });
  expect(
    screen.queryByRole("button", { name: "Retry status check" })
  ).not.toBeInTheDocument();
  expect(status).toHaveBeenCalledTimes(2);
});

it("offers recovery without guessing the service state on an initial network failure", async () => {
  const user = setupUser();
  const status = jest
    .fn()
    .mockRejectedValueOnce(new TypeError("Offline"))
    .mockReturnValue(active);
  mockFetch({ [url]: status });
  render(<LocalIntegrations onRegistered={jest.fn()} />);
  const retry = await screen.findByRole("button", {
    name: "Retry status check",
  });
  expect(
    screen.queryByRole("button", { name: "Launch local integrations" })
  ).not.toBeInTheDocument();
  await user.click(retry);
  await screen.findByRole("button", { name: "Tear down local integrations" });
});

it("offers teardown for registrations left behind by a stopped API worker", async () => {
  const user = setupUser();
  mockFetch({
    [url]: jest
      .fn()
      .mockReturnValueOnce({ ...inactive, registered: true })
      .mockReturnValue(inactive),
    ["POST " + url + "/teardown"]: inactive,
  });
  render(<LocalIntegrations onRegistered={jest.fn()} />);
  await user.click(
    await screen.findByRole("button", { name: "Tear down local integrations" })
  );
  await screen.findByRole("button", { name: "Launch local integrations" });
});

it("ignores a delayed launch after the reopened panel tears down the services", async () => {
  const user = setupUser();
  const registered = jest.fn();
  const launch = deferred<typeof active>();
  let running = false;
  mockFetch({
    [url]: () => (running ? active : inactive),
    ["POST " + url + "/launch"]: () => {
      running = true;
      return launch.promise;
    },
    ["POST " + url + "/teardown"]: () => {
      running = false;
      return inactive;
    },
  });
  const panel = <LocalIntegrations onRegistered={registered} />;
  const { rerender } = render(panel);
  const start = { name: "Launch local integrations" };
  await user.click(await screen.findByRole("button", start));
  rerender(<></>);
  rerender(panel);
  await user.click(
    await screen.findByRole("button", { name: "Tear down local integrations" })
  );
  await screen.findByRole("button", start);
  await act(async () => launch.resolve(active));
  expect(screen.getByRole("button", start)).toBeEnabled();
  expect(registered).not.toHaveBeenCalled();
});

it("checks launch access again after the owner tears down existing services", async () => {
  const user = setupUser();
  let running = true;
  mockFetch({
    [url]: () => (running ? active : new Response(null, { status: 403 })),
    ["POST " + url + "/teardown"]: () => {
      running = false;
      return inactive;
    },
  });
  const { container } = render(<LocalIntegrations onRegistered={jest.fn()} />);
  await user.click(
    await screen.findByRole("button", { name: "Tear down local integrations" })
  );
  await waitFor(() => expect(container).toBeEmptyDOMElement());
});

it("shows workspace fixtures only while the local providers are unregistered", async () => {
  const user = setupUser();
  let running = true;
  mockFetch({
    [url]: () => (running ? active : inactive),
    ["POST " + url + "/teardown"]: () => {
      running = false;
      return inactive;
    },
  });
  function Examples() {
    const { rows } = useExamples("dev", false, {
      revision: null,
      profiles: { integrations: "populated" },
      ids: {},
      records: [],
      run_chats: {},
      mock_chats: [],
      runs: [],
      gallery: { ids: [], total: 0, kept: 0 },
    });
    return <>{rows.integrations?.map((row) => row.name).join(", ")}</>;
  }
  render(
    <>
      <Examples />
      <LocalIntegrations onRegistered={jest.fn()} />
    </>
  );
  const teardown = await screen.findByRole("button", {
    name: "Tear down local integrations",
  });
  expect(screen.queryByText(/Northwind CRM/)).not.toBeInTheDocument();
  await user.click(teardown);
  await screen.findByText(/Northwind CRM/);
});
