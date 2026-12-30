import { useEffect } from "react";
import {
  act,
  fireEvent,
  render,
  screen,
  setupUser,
  waitFor,
  within,
} from "@tests/setup/test-utils";
import type {
  HostedPageGroupShare,
  HostedPageShareRequest,
  HostedPageShares,
  HostedPageUserShare,
} from "@onyx-ai/shared/api";
import { useSWRConfig } from "swr";
import { useCreateModal } from "@opal/components";
import { toast } from "@opal/layouts";
import { DEFAULT_SETTINGS } from "@/lib/settings/hooks";
import { SWR_KEYS } from "@/lib/swr-keys";
import SharePageModal from "@/sections/hosted-pages/SharePageModal";

jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({ user: { id: "ana-id", email: "ana@example.com" } }),
}));

const ARTIFACT_ID = "5b1d2c3e-0000-4000-8000-000000000000";
const SHARES = `/api/chat/pages/${ARTIFACT_ID}/shares`;
const USERS = "/api/users?include_api_keys=false";
const GROUPS = "/api/manage/user-groups/minimal";

const PEOPLE = [
  { id: "ana-id", email: "ana@example.com" },
  { id: "ben-id", email: "ben@example.com" },
  { id: "cara-id", email: "cara@example.com" },
  { id: "dan-id", email: "dan@example.com" },
];
const BEN: HostedPageUserShare = {
  user_id: "ben-id",
  email: "ben@example.com",
  role: "VIEWER",
};
const SALES: HostedPageGroupShare = {
  group_id: 7,
  name: "Sales",
  role: "VIEWER",
};

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status });
}

interface HarnessProps {
  onSaved?: () => void;
}

let readSharesAgain: () => Promise<unknown>;

function Harness({ onSaved }: HarnessProps) {
  const { mutate } = useSWRConfig();
  readSharesAgain = () => mutate(SWR_KEYS.hostedPageShares(ARTIFACT_ID));
  // `toggle` keeps its identity, so the dialog opens once and can close.
  const { toggle, Provider } = useCreateModal();
  useEffect(() => {
    toggle(true);
  }, [toggle]);
  return (
    <Provider>
      <SharePageModal
        artifactId={ARTIFACT_ID}
        name="Sales dashboard"
        ownerEmail="ana@example.com"
        onSaved={onSaved}
      />
    </Provider>
  );
}

describe("SharePageModal", () => {
  let fetchMock: jest.SpiedFunction<typeof fetch>;
  // What the server has. A write that is not refused changes it.
  let shares: HostedPageShares;
  let refusals: Map<string, Response>;
  const writes = () =>
    fetchMock.mock.calls
      .filter(([, init]) => init?.method !== undefined)
      .map(
        ([url, init]) => `${init?.method} ${String(url)} ${init?.body ?? ""}`
      );

  beforeEach(() => {
    shares = { users: [], groups: [] };
    refusals = new Map();
    fetchMock = jest
      .spyOn(global, "fetch")
      .mockImplementation(async (input, init) => {
        const url = String(input);
        if (init?.method === undefined) {
          const refusal = refusals.get(url);
          if (refusal) return refusal;
          if (url === SHARES) return json(shares);
          if (url === USERS) return json(PEOPLE);
          if (url === GROUPS) return json([{ id: 7, name: "Sales" }]);
          throw new Error(`Unmocked request: GET ${url}`);
        }
        const refusal = refusals.get(url);
        if (refusal) return refusal;
        // A write names its share: `users/{id}` or `groups/{id}`.
        const [kind, id] = url.slice(SHARES.length + 1).split("/");
        const users = shares.users.filter((share) => share.user_id !== id);
        const groups = shares.groups.filter(
          (share) => String(share.group_id) !== id
        );
        const person = PEOPLE.find((candidate) => candidate.id === id);
        if (init.method === "PUT") {
          const { role }: HostedPageShareRequest = JSON.parse(
            String(init.body)
          );
          if (kind === "groups") groups.push({ ...SALES, role });
          if (person)
            users.push({ user_id: person.id, email: person.email, role });
        }
        shares = { users, groups };
        return json(null);
      });
  });

  afterEach(() => jest.restoreAllMocks());

  async function openDialog(enterprise = false, onSaved?: () => void) {
    render(<Harness onSaved={onSaved} />, {
      swrConfig: enterprise
        ? {
            fallback: {
              [SWR_KEYS.settings]: {
                ...DEFAULT_SETTINGS,
                ee_features_enabled: true,
              },
              [SWR_KEYS.enterpriseSettings]: {},
            },
          }
        : undefined,
    });
    const dialog = within(await screen.findByRole("dialog"));
    // The owner's row shows once the shares are read.
    expect(await dialog.findByText("ana@example.com (you)")).toBeVisible();
    return dialog;
  }

  async function pick(option: RegExp, typed: string) {
    await setupUser().type(screen.getByRole("combobox"), typed);
    fireEvent.click(await screen.findByRole("option", { name: option }));
  }

  // The picker's list also names the people, so rows are read in the list.
  const people = (dialog: ReturnType<typeof within>) =>
    within(dialog.getByRole("list", { name: "People with access" }));
  const rowOf = (dialog: ReturnType<typeof within>, text: string) =>
    within(
      people(dialog).getByText(text).closest<HTMLElement>("[role=listitem]")!
    );
  const accessOf = (dialog: ReturnType<typeof within>, who: string) =>
    dialog.getByRole("button", { name: `Access of ${who}` });

  async function pickInMenu(
    dialog: ReturnType<typeof within>,
    who: string,
    item: RegExp
  ) {
    await setupUser().click(accessOf(dialog, who));
    fireEvent.click(await screen.findByRole("option", { name: item }));
  }

  test("lists the owner, the users and the groups that the page is shared with", async () => {
    shares = { users: [BEN], groups: [SALES] };
    const dialog = await openDialog();

    // The header shows the name alone. Assistive tech hears what it is for.
    expect(dialog.getByText("Sales dashboard")).toBeVisible();
    expect(
      screen.getByRole("dialog", { name: "Share Sales dashboard" })
    ).toBeVisible();
    expect(
      rowOf(dialog, "ana@example.com (you)").getByText("Owner")
    ).toBeVisible();
    expect(rowOf(dialog, "ben@example.com").getByText("Viewer")).toBeVisible();
    // A group shows as one row, by its name.
    expect(rowOf(dialog, "Sales").getByText("Viewer")).toBeVisible();
    expect(people(dialog).getAllByRole("listitem")).toHaveLength(3);
    // The owner's role is text, with no menu.
    expect(
      rowOf(dialog, "ana@example.com (you)").queryByRole("button")
    ).toBeNull();

    expect(dialog.queryByRole("button", { name: "Save" })).toBeNull();
    expect(dialog.queryByRole("button", { name: "Cancel" })).toBeNull();
    expect(dialog.queryByRole("status")).toBeNull();
    expect(writes()).toEqual([]);
  });

  test("the add field has focus on open, and Escape closes the dialog after typing", async () => {
    await openDialog();
    const field = screen.getByRole("combobox");
    await waitFor(() => expect(field).toHaveFocus());

    const user = setupUser();
    await user.type(field, "zz");
    // The first Escape closes the list of people, the second the dialog.
    await user.keyboard("{Escape}{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  test("the close button closes the dialog", async () => {
    const dialog = await openDialog();
    await setupUser().click(dialog.getByRole("button", { name: "Close" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  test("a pick shares the page at once as viewer, clears the field and closes the list", async () => {
    const success = jest.spyOn(toast, "success");
    const onSaved = jest.fn();
    const dialog = await openDialog(false, onSaved);

    await pick(/cara@example.com/, "cara@");

    await waitFor(() =>
      expect(writes()).toEqual([
        `PUT ${SHARES}/users/cara-id {"role":"VIEWER"}`,
      ])
    );
    expect(rowOf(dialog, "cara@example.com").getByText("Viewer")).toBeVisible();
    expect(screen.getByRole("combobox")).toHaveValue("");
    expect(screen.queryByRole("option")).toBeNull();
    await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1));
    // The row is the confirmation.
    await waitFor(() =>
      expect(accessOf(dialog, "cara@example.com")).toBeEnabled()
    );
    expect(success).not.toHaveBeenCalled();
    expect(screen.getByRole("dialog")).toBeVisible();
  });

  test("Enter picks the first match", async () => {
    const dialog = await openDialog();
    await setupUser().type(
      screen.getByRole("combobox"),
      "dan@{ArrowDown}{Enter}"
    );

    await waitFor(() =>
      expect(writes()).toEqual([`PUT ${SHARES}/users/dan-id {"role":"VIEWER"}`])
    );
    expect(rowOf(dialog, "dan@example.com").getByText("Viewer")).toBeVisible();
  });

  test("a share offers the three roles, with what each allows, and its removal", async () => {
    shares = { users: [BEN], groups: [] };
    const dialog = await openDialog();

    await setupUser().click(accessOf(dialog, "ben@example.com"));
    await screen.findByRole("option", { name: "Remove Access" });
    expect(
      screen.getAllByRole("option").map((option) => option.textContent)
    ).toEqual([
      "ViewerOpens the artifact and reads its comments",
      "CommenterAlso writes and resolves comments",
      "EditorAlso publishes new versions of the artifact",
      "Remove Access",
    ]);
    expect(screen.getByRole("option", { name: /^Viewer/ })).toHaveAttribute(
      "aria-selected",
      "true"
    );
  });

  test("a role change applies at once and sends only that share", async () => {
    const onSaved = jest.fn();
    shares = { users: [BEN], groups: [SALES] };
    const dialog = await openDialog(false, onSaved);

    await pickInMenu(dialog, "ben@example.com", /^Editor/);

    await waitFor(() =>
      expect(writes()).toEqual([`PUT ${SHARES}/users/ben-id {"role":"EDITOR"}`])
    );
    expect(
      await rowOf(dialog, "ben@example.com").findByText("Editor")
    ).toBeVisible();
    await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1));
    await waitFor(() =>
      expect(accessOf(dialog, "ben@example.com")).toBeEnabled()
    );
    expect(rowOf(dialog, "ben@example.com").getByText("Editor")).toBeVisible();
    // The keyboard stays on the row's menu.
    expect(accessOf(dialog, "ben@example.com")).toHaveFocus();
  });

  test("a pick of the role that the share has sends nothing", async () => {
    shares = { users: [BEN], groups: [] };
    const dialog = await openDialog();

    await pickInMenu(dialog, "ben@example.com", /^Viewer/);

    await waitFor(() => expect(screen.queryByRole("option")).toBeNull());
    expect(writes()).toEqual([]);
  });

  test("Remove Access removes the share at once", async () => {
    const onSaved = jest.fn();
    shares = { users: [BEN], groups: [SALES] };
    const dialog = await openDialog(false, onSaved);

    await pickInMenu(dialog, "ben@example.com", /Remove Access/);

    await waitFor(() =>
      expect(people(dialog).queryByText("ben@example.com")).toBeNull()
    );
    expect(writes()).toEqual([`DELETE ${SHARES}/users/ben-id `]);
    await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1));
    expect(rowOf(dialog, "Sales").getByText("Viewer")).toBeVisible();
    // The removed user can be picked again.
    await pick(/ben@example.com/, "ben@");
    expect(
      await rowOf(dialog, "ben@example.com").findByText("Viewer")
    ).toBeVisible();
  });

  test("an add that fails leaves the list as it was and says why", async () => {
    const error = jest.spyOn(toast, "error");
    const onSaved = jest.fn();
    refusals.set(
      `${SHARES}/users/cara-id`,
      json({ detail: "The artifact or the user does not exist." }, 404)
    );
    const dialog = await openDialog(false, onSaved);

    await pick(/cara@example.com/, "cara@");

    await waitFor(() =>
      expect(error).toHaveBeenCalledWith(
        "The artifact or the user does not exist.",
        { description: "Not saved for cara@example.com." }
      )
    );
    await waitFor(() =>
      expect(people(dialog).queryByText("cara@example.com")).toBeNull()
    );
    expect(people(dialog).getAllByRole("listitem")).toHaveLength(1);
    expect(onSaved).not.toHaveBeenCalled();
    expect(screen.getByRole("dialog")).toBeVisible();
  });

  test("a role change that fails goes back to the role that the share has", async () => {
    const error = jest.spyOn(toast, "error");
    shares = { users: [BEN], groups: [] };
    refusals.set(`${SHARES}/users/ben-id`, json({ detail: "" }, 500));
    const dialog = await openDialog();

    await pickInMenu(dialog, "ben@example.com", /^Commenter/);

    // A refusal with no reason gets the dialog's own words.
    await waitFor(() =>
      expect(error).toHaveBeenCalledWith(
        "Could not update the sharing. Try again.",
        { description: "Not saved for ben@example.com." }
      )
    );
    await waitFor(() =>
      expect(accessOf(dialog, "ben@example.com")).toBeEnabled()
    );
    expect(rowOf(dialog, "ben@example.com").getByText("Viewer")).toBeVisible();
    expect(
      rowOf(dialog, "ben@example.com").queryByText("Commenter")
    ).toBeNull();
  });

  test("a removal that fails puts the share back", async () => {
    const error = jest.spyOn(toast, "error");
    shares = { users: [BEN], groups: [] };
    refusals.set(
      `${SHARES}/users/ben-id`,
      json(
        {
          detail:
            "Only the owner of an artifact manages its shares and its data requests.",
        },
        403
      )
    );
    const dialog = await openDialog();

    await pickInMenu(dialog, "ben@example.com", /Remove Access/);

    await waitFor(() =>
      expect(error).toHaveBeenCalledWith(
        "Only the owner of an artifact manages its shares and its data requests.",
        { description: "Not saved for ben@example.com." }
      )
    );
    await waitFor(() =>
      expect(accessOf(dialog, "ben@example.com")).toBeEnabled()
    );
    expect(rowOf(dialog, "ben@example.com").getByText("Viewer")).toBeVisible();
  });

  test("only the row that saves is off, and the dialog stays in use", async () => {
    shares = { users: [BEN], groups: [SALES] };
    const dialog = await openDialog();
    let answer: (response: Response) => void = () => undefined;
    const serve = fetchMock.getMockImplementation()!;
    fetchMock.mockImplementation((input, init) =>
      init?.method === "PUT"
        ? new Promise<Response>((resolve) => {
            answer = resolve;
          })
        : serve(input, init)
    );

    await pickInMenu(dialog, "ben@example.com", /^Editor/);

    await waitFor(() =>
      expect(accessOf(dialog, "ben@example.com")).toBeDisabled()
    );
    // The row shows the new role while the server works.
    expect(rowOf(dialog, "ben@example.com").getByText("Editor")).toBeVisible();
    expect(accessOf(dialog, "Sales")).toBeEnabled();
    expect(screen.getByRole("combobox")).toBeEnabled();
    expect(dialog.getByRole("button", { name: "Copy link" })).toBeEnabled();

    shares = { users: [{ ...BEN, role: "EDITOR" }], groups: [SALES] };
    answer(json(null));
    await waitFor(() =>
      expect(accessOf(dialog, "ben@example.com")).toBeEnabled()
    );
    expect(rowOf(dialog, "ben@example.com").getByText("Editor")).toBeVisible();
  });

  test("the owner and the people with a share are not offered", async () => {
    shares = { users: [BEN], groups: [] };
    await openDialog();
    await setupUser().type(screen.getByRole("combobox"), "example");

    await screen.findByRole("option", { name: /cara@example.com/ });
    expect(
      screen.getAllByRole("option").map((option) => option.textContent)
    ).toEqual(["cara@example.com", "dan@example.com"]);
  });

  test("a person is not offered while their new share saves", async () => {
    const dialog = await openDialog();
    const serve = fetchMock.getMockImplementation()!;
    let answer: (response: Response) => void = () => undefined;
    fetchMock.mockImplementation((input, init) =>
      init?.method === "PUT"
        ? new Promise<Response>((resolve) => {
            answer = resolve;
          })
        : serve(input, init)
    );
    await pick(/cara@example.com/, "cara@");
    await waitFor(() =>
      expect(accessOf(dialog, "cara@example.com")).toBeDisabled()
    );

    await setupUser().type(screen.getByRole("combobox"), "example");
    await screen.findByRole("option", { name: /dan@example.com/ });
    expect(
      screen.queryByRole("option", { name: /cara@example.com/ })
    ).toBeNull();

    shares = {
      users: [{ ...BEN, user_id: "cara-id", email: "cara@example.com" }],
      groups: [],
    };
    answer(json(null));
    await waitFor(() =>
      expect(accessOf(dialog, "cara@example.com")).toBeEnabled()
    );
  });

  test("the search matches the name and not the id of a person", async () => {
    await openDialog();
    // Every user's id ends in "-id".
    await setupUser().type(screen.getByRole("combobox"), "-id");

    expect(await screen.findByText("No items found")).toBeVisible();
    expect(screen.queryByRole("option")).toBeNull();
  });

  test("Enterprise shares the page with a group", async () => {
    const dialog = await openDialog(true);
    expect(
      await screen.findByPlaceholderText("Add users and groups")
    ).toBeVisible();

    await pick(/Sales/, "Sal");

    await waitFor(() =>
      expect(writes()).toEqual([`PUT ${SHARES}/groups/7 {"role":"VIEWER"}`])
    );
    expect(rowOf(dialog, "Sales").getByText("Viewer")).toBeVisible();
    // A group with a share is not offered again.
    await waitFor(() => expect(accessOf(dialog, "Sales")).toBeEnabled());
    await setupUser().type(screen.getByRole("combobox"), "a");
    await screen.findByRole("option", { name: /cara@example.com/ });
    expect(screen.queryByRole("option", { name: /Sales/ })).toBeNull();
  });

  test("Community offers no group", async () => {
    await openDialog();
    expect(screen.getByPlaceholderText("Add users")).toBeVisible();

    await setupUser().type(screen.getByRole("combobox"), "a");
    await screen.findByRole("option", { name: /cara@example.com/ });
    expect(screen.queryByRole("option", { name: /Sales/ })).toBeNull();
    expect(fetchMock).not.toHaveBeenCalledWith(GROUPS);
  });

  test("Copy link copies the page's link and changes no share", async () => {
    const user = setupUser();
    const writeText = jest
      .spyOn(navigator.clipboard, "writeText")
      .mockResolvedValue();
    const dialog = await openDialog();

    await user.click(dialog.getByRole("button", { name: "Copy link" }));

    await waitFor(() =>
      expect(writeText).toHaveBeenCalledWith(
        `${window.location.origin}/artifacts/${ARTIFACT_ID}`
      )
    );
    expect(writes()).toEqual([]);
    expect(screen.getByRole("dialog")).toBeVisible();
  });

  test("a read of the shares in the background keeps the list in step", async () => {
    const dialog = await openDialog();
    shares = { users: [BEN], groups: [] };
    await act(readSharesAgain);

    expect(
      await rowOf(dialog, "ben@example.com").findByText("Viewer")
    ).toBeVisible();
  });

  test("says why when the list of users cannot be read", async () => {
    refusals.set(
      USERS,
      json(
        { detail: "You do not have the required permissions for this action." },
        403
      )
    );
    const dialog = await openDialog();

    const alert = within(await dialog.findByRole("alert"));
    expect(
      alert.getByText("Could not load the people to share with.")
    ).toBeVisible();
    expect(
      alert.getByText(
        "You do not have the required permissions for this action."
      )
    ).toBeVisible();
  });

  test("says why when the shares cannot be read", async () => {
    fetchMock.mockImplementation(async () =>
      json(
        {
          detail:
            "Only the owner of an artifact manages its shares and its data requests.",
        },
        403
      )
    );
    render(<Harness />);

    const dialog = within(await screen.findByRole("dialog"));
    expect(
      await dialog.findByText(
        "Only the owner of an artifact manages its shares and its data requests."
      )
    ).toBeVisible();
    expect(screen.queryByRole("combobox")).toBeNull();
    expect(dialog.getByRole("button", { name: "Copy link" })).toBeEnabled();
  });
});
