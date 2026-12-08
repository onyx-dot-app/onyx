/**
 * @jest-environment jsdom
 */
import {
  act,
  render,
  screen,
  setupUser,
  waitFor,
} from "@tests/setup/test-utils";
import { mockFetch, requestBody } from "@tests/setup/integrationTestUtils";
import type { PlaygroundOnboarding } from "@/lib/playground-onboarding/types";
import PlaygroundOnboardingGate from "@/sections/playground-onboarding/PlaygroundOnboardingGate";

const ONBOARDING_URL = "/api/playground/onboarding";
const CAPS_URL = "/api/manage/admin/playground-caps";
const CONNECTORS_URL = "/api/manage/connector-status";
const FEDERATED_URL = "/api/federated";
const CREATOR = "user-1";

// The caps notice renders Opal markdown. Under Jest, react-markdown's default
// export loads as a module object, so render the source text as is.
jest.mock("react-markdown", () => ({
  __esModule: true,
  default: ({ children }: { children?: string }) => children ?? null,
}));
jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({ user: { id: CREATOR }, isAdmin: true }),
}));
jest.mock("@/lib/settings/hooks", () => ({
  useSettings: () => ({ is_playground: true, logoUrl: null }),
}));

function record(
  fields: Partial<PlaygroundOnboarding> = {}
): PlaygroundOnboarding {
  return {
    owner_user_id: CREATOR,
    role: null,
    team_size: null,
    use_case: null,
    industry: null,
    company_confirmed: null,
    company: null,
    lookup_done: true,
    step: "role",
    source_skipped: false,
    completed_at: null,
    agent_picker_dismissed: false,
    ...fields,
  };
}

/** The requests a file upload makes, after the upload itself. */
const CONNECTOR_CREATION = {
  [`POST /api/manage/admin/connector`]: { id: 7 },
  [`POST /api/manage/credential`]: { id: 9 },
  [`PUT /api/manage/connector/7/credential/9`]: { data: 1 },
  [`POST /api/manage/admin/connector/run-once`]: {},
};
const UPLOAD_URL = "/api/manage/admin/connector/file/upload";
const UPLOADED = { file_paths: ["a"], file_names: ["handbook.txt"] };

/** Opens the file upload, picks a file and starts indexing. */
async function uploadAFile(user: ReturnType<typeof setupUser>): Promise<void> {
  await user.click(await screen.findByText("Upload from local files"));
  const picker = (
    await screen.findByTestId("onboarding-upload")
  ).querySelector<HTMLInputElement>('input[type="file"]');
  if (!picker) throw new Error("No file input");
  await user.upload(
    picker,
    new File(["16 weeks of leave"], "handbook.txt", { type: "text/plain" })
  );
  await user.click(screen.getByRole("button", { name: "Start indexing" }));
}

afterEach(() => {
  jest.restoreAllMocks();
});

describe("playground onboarding gate", () => {
  test("asks the creator, and a tap saves the answer and the next step", async () => {
    const fetchMock = mockFetch({
      [`GET ${ONBOARDING_URL}`]: record(),
      [`PATCH ${ONBOARDING_URL}`]: record({ role: "other", step: "team_size" }),
    });
    const user = setupUser();
    render(<PlaygroundOnboardingGate />);

    await user.click(await screen.findByText("Something else"));

    expect(
      await screen.findByRole("heading", { name: "How big is your team?" })
    ).toBeInTheDocument();
    expect(requestBody(fetchMock, "PATCH", ONBOARDING_URL)).toEqual({
      role: "other",
      step: "team_size",
    });
  });

  test.each([
    ["another admin", record({ owner_user_id: "someone-else" })],
    ["the finished creator", record({ step: "done" })],
  ])("shows nothing to %s", async (_who, stored) => {
    const fetchMock = mockFetch({ [`GET ${ONBOARDING_URL}`]: stored });
    render(<PlaygroundOnboardingGate />);

    // Let the record arrive and render before checking that nothing shows.
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    await act(async () => {
      await fetchMock.mock.results[0]?.value;
    });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  test("confirming the company found saves its industry", async () => {
    const fetchMock = mockFetch({
      [`GET ${ONBOARDING_URL}`]: record({
        step: "industry",
        company: {
          company_name: "Acme",
          industry: "computer software",
          employee_count: 120,
          size: "51-200",
        },
      }),
      [`PATCH ${ONBOARDING_URL}`]: record({ step: "source" }),
    });
    const user = setupUser();
    render(<PlaygroundOnboardingGate />);

    expect(await screen.findByText("Acme")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Yes, that's right" }));

    await waitFor(() =>
      expect(requestBody(fetchMock, "PATCH", ONBOARDING_URL)).toEqual({
        company_confirmed: true,
        industry: "computer software",
        step: "source",
      })
    );
  });

  test("asks for the industry when no company was found", async () => {
    const fetchMock = mockFetch({
      [`GET ${ONBOARDING_URL}`]: record({ step: "industry" }),
      [`PATCH ${ONBOARDING_URL}`]: record({ step: "source" }),
    });
    const user = setupUser();
    render(<PlaygroundOnboardingGate />);

    await user.click(await screen.findByText("Healthcare"));

    await waitFor(() =>
      expect(requestBody(fetchMock, "PATCH", ONBOARDING_URL)).toEqual({
        industry: "healthcare",
        step: "source",
      })
    );
  });

  test("runs the company lookup when it has not run yet", async () => {
    const fetchMock = mockFetch({
      [`GET ${ONBOARDING_URL}`]: record({ lookup_done: false }),
      [`POST ${ONBOARDING_URL}/company-lookup`]: record({ lookup_done: true }),
    });
    render(<PlaygroundOnboardingGate />);

    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        `${ONBOARDING_URL}/company-lookup`,
        expect.objectContaining({ method: "POST" })
      )
    );
  });

  test("an answer saved while the lookup runs still moves on", async () => {
    let finishLookup: (body: unknown) => void = () => {};
    let finishSave: (body: unknown) => void = () => {};
    mockFetch({
      [`GET ${ONBOARDING_URL}`]: record({ lookup_done: false }),
      [`POST ${ONBOARDING_URL}/company-lookup`]: () =>
        new Promise((resolve) => {
          finishLookup = resolve;
        }),
      [`PATCH ${ONBOARDING_URL}`]: () =>
        new Promise((resolve) => {
          finishSave = resolve;
        }),
    });
    const user = setupUser();
    render(<PlaygroundOnboardingGate />);

    // The lookup answers while the save is still on its way.
    await user.click(await screen.findByText("Something else"));
    await act(async () => {
      finishLookup(record({ lookup_done: true }));
    });
    await act(async () => {
      finishSave(record({ role: "other", step: "team_size" }));
    });

    expect(
      await screen.findByRole("heading", { name: "How big is your team?" })
    ).toBeInTheDocument();
  });

  test("a confirmed company without an industry asks for one", async () => {
    const fetchMock = mockFetch({
      [`GET ${ONBOARDING_URL}`]: record({
        step: "industry",
        company: {
          company_name: "Acme",
          industry: null,
          employee_count: null,
          size: "11-50",
        },
      }),
      [`PATCH ${ONBOARDING_URL}`]: record({ step: "source" }),
    });
    const user = setupUser();
    render(<PlaygroundOnboardingGate />);

    await user.click(
      await screen.findByRole("button", { name: "Yes, that's right" })
    );
    await user.click(await screen.findByText("Retail"));

    await waitFor(() =>
      expect(requestBody(fetchMock, "PATCH", ONBOARDING_URL)).toEqual({
        industry: "retail",
        company_confirmed: true,
        step: "source",
      })
    );
  });

  test("the creator can leave the source for later", async () => {
    const fetchMock = mockFetch({
      [`GET ${ONBOARDING_URL}`]: record({ step: "source", use_case: "hr" }),
      [`GET ${CAPS_URL}`]: { connectors: { used: 0, limit: 5 } },
      [`GET ${CONNECTORS_URL}`]: [],
      [`PATCH ${ONBOARDING_URL}`]: record({ step: "done" }),
    });
    const user = setupUser();
    render(<PlaygroundOnboardingGate />);

    expect(await screen.findByText("Google Drive")).toBeInTheDocument();
    await user.click(
      screen.getByRole("button", { name: "I'll do this later" })
    );

    await waitFor(() =>
      expect(requestBody(fetchMock, "PATCH", ONBOARDING_URL)).toEqual({
        source_skipped: true,
        step: "done",
      })
    );
  });

  test("a connector added from the admin pages moves on to indexing", async () => {
    const fetchMock = mockFetch({
      [`GET ${ONBOARDING_URL}`]: record({ step: "source" }),
      // No connector cap here, as on a tenant whose cap sales lifted.
      [`GET ${CAPS_URL}`]: {},
      [`GET ${CONNECTORS_URL}`]: [{ cc_pair_id: 1, source: "file" }],
      [`PATCH ${ONBOARDING_URL}`]: record({ step: "indexing" }),
    });
    render(<PlaygroundOnboardingGate />);

    await waitFor(() =>
      expect(requestBody(fetchMock, "PATCH", ONBOARDING_URL)).toEqual({
        step: "indexing",
      })
    );
  });

  test("Continue retries a failed move to indexing", async () => {
    let patches = 0;
    mockFetch({
      [`GET ${ONBOARDING_URL}`]: record({ step: "source" }),
      [`GET ${CAPS_URL}`]: {},
      [`GET ${CONNECTORS_URL}`]: [{ cc_pair_id: 1, source: "file" }],
      [`GET ${FEDERATED_URL}`]: [],
      [`PATCH ${ONBOARDING_URL}`]: () => {
        patches += 1;
        return patches === 1
          ? new Response(JSON.stringify({ detail: "down" }), { status: 500 })
          : record({ step: "indexing" });
      },
    });
    const user = setupUser();
    render(<PlaygroundOnboardingGate />);

    const retry = await screen.findByRole("button", { name: "Continue" });
    await waitFor(() => expect(patches).toBe(1));
    await waitFor(() => expect(retry).toBeEnabled());
    await user.click(retry);

    await waitFor(() => expect(patches).toBe(2));
  });

  test("uploaded files become the first connector and move on to indexing", async () => {
    let uploaded = false;
    const fetchMock = mockFetch({
      [`GET ${ONBOARDING_URL}`]: record({ step: "source", use_case: "hr" }),
      [`GET ${CAPS_URL}`]: { connectors: { used: 0, limit: 5 } },
      [`GET ${CONNECTORS_URL}`]: () =>
        uploaded ? [{ cc_pair_id: 1, source: "file" }] : [],
      [`GET ${FEDERATED_URL}`]: [],
      [`POST ${UPLOAD_URL}`]: () => {
        uploaded = true;
        return UPLOADED;
      },
      ...CONNECTOR_CREATION,
      [`PATCH ${ONBOARDING_URL}`]: record({ step: "indexing" }),
    });
    render(<PlaygroundOnboardingGate />);

    await uploadAFile(setupUser());

    await waitFor(() =>
      expect(requestBody(fetchMock, "PATCH", ONBOARDING_URL)).toEqual({
        step: "indexing",
      })
    );
    // The backend rejects a null group list.
    expect(
      requestBody(fetchMock, "PUT", "/api/manage/connector/7/credential/9")
    ).toMatchObject({ access_type: "public", groups: [] });
  });

  test("Back waits for the upload, and a failed one can be tried again", async () => {
    let failUpload: (error: Error) => void = () => {};
    mockFetch({
      [`GET ${ONBOARDING_URL}`]: record({ step: "source", use_case: "hr" }),
      [`GET ${CAPS_URL}`]: { connectors: { used: 0, limit: 5 } },
      [`GET ${CONNECTORS_URL}`]: [],
      [`GET ${FEDERATED_URL}`]: [],
      [`POST ${UPLOAD_URL}`]: () =>
        new Promise((_resolve, reject) => {
          failUpload = reject;
        }),
    });
    render(<PlaygroundOnboardingGate />);

    await uploadAFile(setupUser());
    expect(screen.getByRole("button", { name: "Back" })).toBeDisabled();
    await act(async () => {
      failUpload(new Error("connection lost"));
    });

    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "Start indexing" })
      ).toBeEnabled()
    );
    expect(screen.getByRole("button", { name: "Back" })).toBeEnabled();
  });

  test("a failed move after an upload is retried without a second upload", async () => {
    let uploads = 0;
    let patches = 0;
    mockFetch({
      [`GET ${ONBOARDING_URL}`]: record({ step: "source", use_case: "hr" }),
      [`GET ${CAPS_URL}`]: { connectors: { used: 0, limit: 5 } },
      [`GET ${CONNECTORS_URL}`]: () =>
        uploads > 0 ? [{ cc_pair_id: 1, source: "file" }] : [],
      [`GET ${FEDERATED_URL}`]: [],
      [`POST ${UPLOAD_URL}`]: () => {
        uploads += 1;
        return UPLOADED;
      },
      ...CONNECTOR_CREATION,
      [`PATCH ${ONBOARDING_URL}`]: () => {
        patches += 1;
        return patches === 1
          ? new Response(JSON.stringify({ detail: "down" }), { status: 500 })
          : record({ step: "indexing" });
      },
    });
    const user = setupUser();
    render(<PlaygroundOnboardingGate />);

    await uploadAFile(user);
    // The sources show the new connector, with Continue to retry the move.
    const retry = await screen.findByRole("button", { name: "Continue" });
    await waitFor(() => expect(retry).toBeEnabled());
    await user.click(retry);

    await waitFor(() => expect(patches).toBe(2));
    expect(uploads).toBe(1);
  });

  test("an upload that fails after creating the connector still moves on", async () => {
    let uploads = 0;
    const fetchMock = mockFetch({
      [`GET ${ONBOARDING_URL}`]: record({ step: "source", use_case: "hr" }),
      [`GET ${CAPS_URL}`]: { connectors: { used: 0, limit: 5 } },
      [`GET ${CONNECTORS_URL}`]: () =>
        uploads > 0 ? [{ cc_pair_id: 1, source: "file" }] : [],
      [`GET ${FEDERATED_URL}`]: [],
      [`POST ${UPLOAD_URL}`]: () => {
        uploads += 1;
        return UPLOADED;
      },
      ...CONNECTOR_CREATION,
      [`POST /api/manage/admin/connector/run-once`]: () =>
        new Response(JSON.stringify({ detail: "busy" }), { status: 500 }),
      [`PATCH ${ONBOARDING_URL}`]: record({ step: "indexing" }),
    });
    render(<PlaygroundOnboardingGate />);

    await uploadAFile(setupUser());

    await waitFor(() =>
      expect(requestBody(fetchMock, "PATCH", ONBOARDING_URL)).toEqual({
        step: "indexing",
      })
    );
    expect(uploads).toBe(1);
  });

  test("a created connector moves on when the connector list fails to load", async () => {
    let uploads = 0;
    const fetchMock = mockFetch({
      [`GET ${ONBOARDING_URL}`]: record({ step: "source", use_case: "hr" }),
      [`GET ${CAPS_URL}`]: { connectors: { used: 0, limit: 5 } },
      [`GET ${CONNECTORS_URL}`]: () =>
        uploads > 0
          ? new Response(JSON.stringify({ detail: "down" }), { status: 500 })
          : [],
      [`GET ${FEDERATED_URL}`]: [],
      [`POST ${UPLOAD_URL}`]: () => {
        uploads += 1;
        return UPLOADED;
      },
      ...CONNECTOR_CREATION,
      [`PATCH ${ONBOARDING_URL}`]: record({ step: "indexing" }),
    });
    render(<PlaygroundOnboardingGate />);

    await uploadAFile(setupUser());

    await waitFor(() =>
      expect(requestBody(fetchMock, "PATCH", ONBOARDING_URL)).toEqual({
        step: "indexing",
      })
    );
    expect(uploads).toBe(1);
  });

  test("Back from the file upload returns to the sources without a save", async () => {
    const fetchMock = mockFetch({
      [`GET ${ONBOARDING_URL}`]: record({ step: "source", use_case: "hr" }),
      [`GET ${CAPS_URL}`]: { connectors: { used: 0, limit: 5 } },
      [`GET ${CONNECTORS_URL}`]: [],
      [`GET ${FEDERATED_URL}`]: [],
    });
    const user = setupUser();
    render(<PlaygroundOnboardingGate />);

    await user.click(await screen.findByText("Upload from local files"));
    await screen.findByRole("heading", { name: "Upload files" });
    await user.click(screen.getByRole("button", { name: "Back" }));

    expect(
      await screen.findByRole("heading", { name: "Connect your first source" })
    ).toBeInTheDocument();
    expect(
      fetchMock.mock.calls.some(([, init]) => init?.method === "PATCH")
    ).toBe(false);
  });

  test("Go to chat finishes onboarding once the first source is indexed", async () => {
    const fetchMock = mockFetch({
      [`GET ${ONBOARDING_URL}`]: record({ step: "indexing" }),
      [`GET ${CONNECTORS_URL}`]: [
        { cc_pair_id: 1, source: "file", has_successful_run: true },
      ],
      [`PATCH ${ONBOARDING_URL}`]: record({ step: "done" }),
    });
    const user = setupUser();
    render(<PlaygroundOnboardingGate />);

    expect(
      await screen.findByText("Your first source is indexed.")
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Go to chat" }));

    await waitFor(() =>
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument()
    );
    expect(requestBody(fetchMock, "PATCH", ONBOARDING_URL)).toEqual({
      step: "done",
    });
  });

  test("a federated first source shows no indexing to wait for", async () => {
    mockFetch({
      [`GET ${ONBOARDING_URL}`]: record({ step: "indexing" }),
      [`GET ${CONNECTORS_URL}`]: [],
    });
    render(<PlaygroundOnboardingGate />);

    expect(
      await screen.findByRole("heading", { name: "Indexing started" })
    ).toBeInTheDocument();
    expect(
      screen.queryByText("Indexing your first source…")
    ).not.toBeInTheDocument();
  });
});
