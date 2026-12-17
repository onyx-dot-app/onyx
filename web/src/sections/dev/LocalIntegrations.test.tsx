import useSWR from "swr";
import { render, screen, setupUser, waitFor } from "@tests/setup/test-utils";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import { errorHandlingFetcher } from "@/lib/fetcher";
import { SWR_KEYS } from "@/lib/swr-keys";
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

it("hides the controls when the backend does not expose local providers", async () => {
  const onError = jest.fn();
  mockFetch({ [url]: new Response(null, { status: 404 }) });
  const { container } = render(<LocalIntegrations onRegistered={jest.fn()} />, {
    swrConfig: { onError },
  });
  await waitFor(() => expect(onError).toHaveBeenCalled());
  expect(container).toBeEmptyDOMElement();
});
