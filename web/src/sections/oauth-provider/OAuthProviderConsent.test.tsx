import { render, screen, setupUser, waitFor } from "@tests/setup/test-utils";
import OAuthProviderConsent from "@/sections/oauth-provider/OAuthProviderConsent";
import { submitOAuthProviderConsent } from "@/lib/oauth-provider/api";

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  useRouter: () => ({ replace: jest.fn() }),
}));
jest.mock("@/lib/oauth-provider/api", () => ({
  submitOAuthProviderConsent: jest.fn(),
}));

const submit = jest.mocked(submitOAuthProviderConsent);
const requestId = "a".repeat(43);
const details = {
  client_name: "Onyx test client",
  registration: "dynamic_registration",
  verified: false,
  redirect_host: "127.0.0.1",
  client_id_host: null,
  account_email: "user@example.com",
  workspace_name: "Onyx workspace",
  scopes: ["read:search"],
  csrf_token: "c".repeat(43),
};

beforeEach(() => {
  submit.mockReset();
  submit.mockImplementation(() => new Promise<string>(() => {}));
});

afterEach(() => jest.restoreAllMocks());

test.each(["allow", "deny"] as const)(
  "requires an explicit %s decision",
  async (decision) => {
    jest
      .spyOn(global, "fetch")
      .mockResolvedValue(new Response(JSON.stringify(details)));
    const user = setupUser();

    render(<OAuthProviderConsent requestId={requestId} userId="owner" />);

    await screen.findByText(
      "Allow the unverified app Onyx test client to search Onyx?"
    );
    expect(submit).not.toHaveBeenCalled();
    await user.click(
      screen.getByRole("button", {
        name: decision === "allow" ? "Allow access" : "Deny",
      })
    );
    expect(submit).toHaveBeenCalledTimes(1);
    expect(submit).toHaveBeenCalledWith(
      requestId,
      details.csrf_token,
      decision
    );
    await user.click(screen.getByRole("button", { name: "Deny" }));
    expect(submit).toHaveBeenCalledTimes(1);
  }
);

test("explains failure without retrying an uncertain approval", async () => {
  jest
    .spyOn(global, "fetch")
    .mockResolvedValue(new Response(JSON.stringify(details)));
  submit.mockRejectedValue(new Error("connection lost"));
  const user = setupUser();

  render(<OAuthProviderConsent requestId={requestId} userId="owner" />);

  await user.click(await screen.findByRole("button", { name: "Allow access" }));
  await screen.findByRole("alert");
  expect(
    screen.getByText(
      "Authorization could not finish. Start again from your app."
    )
  ).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Allow access" }));
  expect(submit).toHaveBeenCalledTimes(1);
});

test("offers retry when the request service is unavailable", async () => {
  const fetchMock = jest
    .spyOn(global, "fetch")
    .mockResolvedValueOnce(new Response("{}", { status: 503 }));
  const user = setupUser();

  render(<OAuthProviderConsent requestId={requestId} userId="owner" />);

  await screen.findByRole("alert");
  fetchMock.mockResolvedValueOnce(new Response(JSON.stringify(details)));
  await user.click(screen.getByRole("button", { name: "Try again" }));
  await waitFor(() =>
    expect(
      screen.getByRole("button", { name: "Allow access" })
    ).toBeInTheDocument()
  );
  expect(submit).not.toHaveBeenCalled();
});

test("renders client-supplied names as text", async () => {
  jest.spyOn(global, "fetch").mockResolvedValue(
    new Response(
      JSON.stringify({
        ...details,
        client_name: "<img src=x onerror=alert(1)>",
      })
    )
  );

  const { container } = render(
    <OAuthProviderConsent requestId={requestId} userId="owner" />
  );

  await screen.findByText(
    "Allow the unverified app <img src=x onerror=alert(1)> to search Onyx?"
  );
  expect(container.querySelector("img")).toBeNull();
});

test.each([
  [details, "The app gave itself this name."],
  [
    {
      ...details,
      client_name: "Claude",
      registration: "client_id_metadata_document",
      redirect_host: "receiver.example",
      client_id_host: "client.example",
    },
    "The app name comes from client.example.",
  ],
])(
  "marks the app as unverified and names where access goes",
  async (consent, nameSource) => {
    jest
      .spyOn(global, "fetch")
      .mockResolvedValue(new Response(JSON.stringify(consent)));

    render(<OAuthProviderConsent requestId={requestId} userId="owner" />);

    await screen.findByText(
      `Allow the unverified app ${consent.client_name} to search Onyx?`
    );
    expect(
      screen.getByText("This app is not verified by Onyx")
    ).toBeInTheDocument();
    expect(
      screen.getByText("Only allow it if you started this connection yourself.")
    ).toBeInTheDocument();
    expect(
      screen.getByText(`Sends access to: ${consent.redirect_host}`)
    ).toBeInTheDocument();
    expect(screen.getByText(nameSource)).toBeInTheDocument();
  }
);
