import { render, screen, waitFor } from "@tests/setup/test-utils";
import userEvent from "@testing-library/user-event";
import { mockFetch } from "@tests/setup/integrationTestUtils";
import { toast } from "@opal/layouts";
import { draftKey } from "@/hooks/useDraft";
import CreateAgentPage from "@/sections/agents/CreateAgentPage";
import messages from "@/i18n/messages/en.json";

jest.mock("next/navigation", () => ({
  ...jest.requireActual<typeof import("@tests/setup/mocks/nextNavigation")>(
    "@tests/setup/mocks/nextNavigation"
  ).nextNavigationMock,
  usePathname: () => "/app/customize/agents/new",
}));

jest.mock("@/lib/projects/providers", () => ({
  ...jest.requireActual("@/lib/projects/providers"),
  useProjectsContext: () => ({ allRecentFiles: [], beginUpload: jest.fn() }),
}));

afterEach(() => {
  sessionStorage.clear();
  jest.restoreAllMocks();
});

test("a failed share of a restored draft keeps its levels for Retry", async () => {
  // A draft of the editor before the tabs, with share levels.
  sessionStorage.setItem(
    draftKey("agent-editor", "new"),
    JSON.stringify({
      name: "Drafted agent",
      shared_draft: {
        userShares: [{ user: { id: "user-1" }, permission: "EDITOR" }],
        groupShares: [],
        isPublic: false,
        publicPermission: "VIEWER",
      },
    })
  );
  let shares = 0;
  const fetchMock = mockFetch({
    "/api/tool": [],
    "POST /api/persona": { id: 9, name: "Drafted agent" },
    "PATCH /api/persona/9/share": () =>
      shares++ === 0
        ? new Response('{"detail":"down"}', { status: 500 })
        : null,
  });
  const failure = jest.spyOn(toast, "error");
  const dismiss = jest.spyOn(toast, "dismiss");
  render(<CreateAgentPage />);

  await waitFor(() =>
    expect(screen.getByRole("textbox", { name: /name/i })).toHaveValue(
      "Drafted agent"
    )
  );
  await userEvent.click(
    screen.getByRole("button", {
      name: messages.agents.editor.header.create.label,
    })
  );

  await waitFor(() => expect(failure).toHaveBeenCalled());
  const options = failure.mock.calls.at(-1)?.[1];
  expect(options?.duration).toBe(Infinity);
  options?.action?.onClick();

  await waitFor(() => expect(dismiss).toHaveBeenCalledWith("agent-share-9"));
  const bodies = fetchMock.mock.calls
    .filter(([input]) => String(input) === "/api/persona/9/share")
    .map(([, init]) => JSON.parse(String(init?.body)));
  expect(bodies).toHaveLength(2);
  expect(bodies[1].user_shares).toEqual([
    { user_id: "user-1", permission: "EDITOR" },
  ]);
});
