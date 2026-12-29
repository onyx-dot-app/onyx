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
const WARNING = "Viewers see all the data on this page";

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
        if (init.method === "PUT" && kind === "groups") groups.push(SALES);
        if (init.method === "PUT" && person)
          users.push({
            user_id: person.id,
            email: person.email,
            role: "VIEWER",
          });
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

  // The picker's list also names the people, so rows are read in the table.
  const people = (dialog: ReturnType<typeof within>) =>
    within(dialog.getByRole("table", { name: "People with access" }));
  const rowOf = (dialog: ReturnType<typeof within>, text: string) =>
    within(people(dialog).getByText(text).closest("tr")!);
  const saveButton = (dialog: ReturnType<typeof within>) =>
    dialog.getByRole("button", { name: "Save" });

  test("lists the owner, the users and the groups that the page is shared with", async () => {
    shares = { users: [BEN], groups: [SALES] };
    const dialog = await openDialog();

    expect(dialog.getByText("Sales dashboard")).toBeVisible();
    expect(
      rowOf(dialog, "ana@example.com (you)").getByText("Owner")
    ).toBeVisible();
    expect(rowOf(dialog, "ben@example.com").getByText("Viewer")).toBeVisible();
    // A group shows as one row, by its name.
    expect(rowOf(dialog, "Sales").getByText("Viewer")).toBeVisible();
    expect(people(dialog).getAllByRole("row")).toHaveLength(3);

    expect(dialog.getByRole("button", { name: "Copy link" })).toBeEnabled();
    expect(saveButton(dialog)).toBeDisabled();
    expect(dialog.queryByText(WARNING)).toBeNull();
    expect(writes()).toEqual([]);
  });

  test("a new share shows the warning first, and Save shares the page with a viewer", async () => {
    const success = jest.spyOn(toast, "success");
    const dialog = await openDialog();
    expect(dialog.queryByText(WARNING)).toBeNull();

    await pick(/cara@example.com/, "cara@");
    expect(rowOf(dialog, "cara@example.com").getByText("Viewer")).toBeVisible();
    expect(dialog.getByText(WARNING)).toBeVisible();
    // Outside the part of the dialog that scrolls.
    expect(dialog.getByText(WARNING).closest(".opal-modal-body")).toBeNull();
    expect(
      dialog.getByText(
        "The page gets its data on your login. A viewer who cannot read the source still sees that data."
      )
    ).toBeVisible();
    // Nothing is shared before the owner confirms.
    expect(writes()).toEqual([]);

    await setupUser().click(saveButton(dialog));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(writes()).toEqual([`PUT ${SHARES}/users/cara-id {"role":"VIEWER"}`]);
    expect(success).toHaveBeenCalledWith("Sharing updated.");
  });

  test("a share offers no role to pick, only its removal", async () => {
    shares = { users: [BEN], groups: [] };
    const dialog = await openDialog();

    await setupUser().click(
      dialog.getByRole("button", { name: "Access of ben@example.com" })
    );
    await screen.findByRole("option", { name: "Remove Access" });
    expect(
      screen.getAllByRole("option").map((option) => option.textContent)
    ).toEqual(["Remove Access"]);
  });

  test("removes a share on Save, with no warning", async () => {
    shares = { users: [BEN], groups: [SALES] };
    const dialog = await openDialog();

    await setupUser().click(
      dialog.getByRole("button", { name: "Access of ben@example.com" })
    );
    fireEvent.click(
      await screen.findByRole("option", { name: "Remove Access" })
    );
    await waitFor(() =>
      expect(people(dialog).queryByText("ben@example.com")).toBeNull()
    );
    expect(people(dialog).getByText("Sales")).toBeVisible();
    expect(dialog.queryByText(WARNING)).toBeNull();
    expect(writes()).toEqual([]);

    await setupUser().click(saveButton(dialog));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(writes()).toEqual([`DELETE ${SHARES}/users/ben-id `]);
  });

  test("Cancel keeps the shares as they were", async () => {
    const dialog = await openDialog();
    await pick(/cara@example.com/, "cara@");
    await setupUser().click(dialog.getByRole("button", { name: "Cancel" }));

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(writes()).toEqual([]);
  });

  test("the owner cannot be picked", async () => {
    await openDialog();
    await setupUser().type(screen.getByRole("combobox"), "ana@");

    expect(
      await screen.findByRole("option", { name: /ana@example.com/ })
    ).toHaveAttribute("aria-disabled", "true");
  });

  test("Enterprise shares the page with a group", async () => {
    const dialog = await openDialog(true);
    expect(
      await screen.findByPlaceholderText("Add users and groups")
    ).toBeVisible();

    await pick(/Sales/, "Sal");
    expect(rowOf(dialog, "Sales").getByText("Viewer")).toBeVisible();
    expect(dialog.getByText(WARNING)).toBeVisible();

    await setupUser().click(saveButton(dialog));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(writes()).toEqual([`PUT ${SHARES}/groups/7 {"role":"VIEWER"}`]);
  });

  test("Community offers no group", async () => {
    await openDialog();
    expect(screen.getByPlaceholderText("Add users")).toBeVisible();

    await setupUser().type(screen.getByRole("combobox"), "a");
    await screen.findByRole("option", { name: /cara@example.com/ });
    expect(screen.queryByRole("option", { name: /Sales/ })).toBeNull();
    expect(fetchMock).not.toHaveBeenCalledWith(GROUPS);
  });

  async function removeInDraft(dialog: ReturnType<typeof within>, who: string) {
    await setupUser().click(
      dialog.getByRole("button", { name: `Access of ${who}` })
    );
    fireEvent.click(
      await screen.findByRole("option", { name: "Remove Access" })
    );
    await waitFor(() => expect(people(dialog).queryByText(who)).toBeNull());
  }

  test("a save that fails in part keeps the failed change and names who it failed for", async () => {
    const error = jest.spyOn(toast, "error");
    const success = jest.spyOn(toast, "success");
    const onSaved = jest.fn();
    refusals.set(
      `${SHARES}/users/cara-id`,
      json({ detail: "The page or the user does not exist." }, 404)
    );
    const dialog = await openDialog(false, onSaved);
    await pick(/cara@example.com/, "cara@");
    await pick(/dan@example.com/, "dan@");

    await setupUser().click(saveButton(dialog));
    await waitFor(() =>
      expect(error).toHaveBeenCalledWith(
        "The page or the user does not exist.",
        { description: "Not saved for cara@example.com." }
      )
    );
    expect(success).not.toHaveBeenCalled();
    expect(onSaved).toHaveBeenCalledTimes(1);
    // The share that the server took is in, and the refused one waits.
    expect(await people(dialog).findByText("dan@example.com")).toBeVisible();
    expect(people(dialog).getByText("cara@example.com")).toBeVisible();
    expect(dialog.getByText(WARNING)).toBeVisible();
    expect(shares.users.map((share) => share.email)).toEqual([
      "dan@example.com",
    ]);

    // The next Save sends only the change that failed.
    refusals.clear();
    fetchMock.mockClear();
    await waitFor(() => expect(saveButton(dialog)).toBeEnabled());
    await setupUser().click(saveButton(dialog));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(writes()).toEqual([`PUT ${SHARES}/users/cara-id {"role":"VIEWER"}`]);
    expect(onSaved).toHaveBeenCalledTimes(2);
  });

  test("a save that fails for every change tells the page nothing", async () => {
    const onSaved = jest.fn();
    const error = jest.spyOn(toast, "error");
    refusals.set(`${SHARES}/users/cara-id`, json({ detail: "" }, 500));
    const dialog = await openDialog(false, onSaved);
    await pick(/cara@example.com/, "cara@");

    await setupUser().click(saveButton(dialog));
    await waitFor(() => expect(error).toHaveBeenCalled());
    expect(onSaved).not.toHaveBeenCalled();
  });

  test("a share that is removed and added again before Save changes nothing", async () => {
    shares = { users: [BEN], groups: [] };
    const dialog = await openDialog();
    await removeInDraft(dialog, "ben@example.com");
    expect(saveButton(dialog)).toBeEnabled();

    await pick(/ben@example.com/, "ben@");
    expect(rowOf(dialog, "ben@example.com").getByText("Viewer")).toBeVisible();
    expect(dialog.queryByText(WARNING)).toBeNull();
    expect(saveButton(dialog)).toBeDisabled();
    expect(writes()).toEqual([]);
  });

  test("a share that the draft removes and the server lost can be added again", async () => {
    shares = { users: [BEN], groups: [] };
    const dialog = await openDialog();
    await removeInDraft(dialog, "ben@example.com");

    // The owner removes it in another tab, and this one reads the shares again.
    shares = { users: [], groups: [] };
    await act(async () => {
      await readSharesAgain();
    });
    await waitFor(() => expect(saveButton(dialog)).toBeDisabled());

    await pick(/ben@example.com/, "ben@");
    expect(rowOf(dialog, "ben@example.com").getByText("Viewer")).toBeVisible();
    expect(dialog.getByText(WARNING)).toBeVisible();
    await setupUser().click(saveButton(dialog));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(writes()).toEqual([`PUT ${SHARES}/users/ben-id {"role":"VIEWER"}`]);
  });

  test("a share whose removal went through can be added again after a save that failed in part", async () => {
    const error = jest.spyOn(toast, "error");
    shares = { users: [BEN], groups: [] };
    refusals.set(`${SHARES}/users/cara-id`, json({ detail: "" }, 500));
    const dialog = await openDialog();
    await removeInDraft(dialog, "ben@example.com");
    await pick(/cara@example.com/, "cara@");
    await setupUser().click(saveButton(dialog));
    await waitFor(() => expect(error).toHaveBeenCalled());
    expect(shares.users).toEqual([]);
    await waitFor(() => expect(saveButton(dialog)).toBeEnabled());

    await pick(/ben@example.com/, "ben@");
    expect(rowOf(dialog, "ben@example.com").getByText("Viewer")).toBeVisible();

    refusals.clear();
    fetchMock.mockClear();
    await setupUser().click(saveButton(dialog));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(writes().sort()).toEqual([
      `PUT ${SHARES}/users/ben-id {"role":"VIEWER"}`,
      `PUT ${SHARES}/users/cara-id {"role":"VIEWER"}`,
    ]);
  });

  test("a refusal with no reason gets the dialog's own words", async () => {
    const error = jest.spyOn(toast, "error");
    refusals.set(`${SHARES}/users/cara-id`, json({ detail: "" }, 500));
    const dialog = await openDialog();
    await pick(/cara@example.com/, "cara@");

    await setupUser().click(saveButton(dialog));
    await waitFor(() =>
      expect(error).toHaveBeenCalledWith(
        "Could not update the sharing. Try again.",
        { description: "Not saved for cara@example.com." }
      )
    );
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
      json({ detail: "Only the owner of a page manages its shares." }, 403)
    );
    render(<Harness />);

    const dialog = within(await screen.findByRole("dialog"));
    expect(
      await dialog.findByText("Only the owner of a page manages its shares.")
    ).toBeVisible();
    expect(screen.queryByRole("combobox")).toBeNull();
    expect(saveButton(dialog)).toBeDisabled();
  });
});
