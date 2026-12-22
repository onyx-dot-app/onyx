import {
  act,
  fireEvent,
  render,
  screen,
  setupUser,
  waitFor,
} from "@tests/setup/test-utils";
import BulkSkillSharingModal from "@/sections/modals/skills/BulkSkillSharingModal";
import { customFixture } from "@/lib/skills/__fixtures__/picker";
import type { PublishAction } from "@/lib/skills/types";
import { FetchError } from "@/lib/fetcher";

function owned(count: number, publishAction: PublishAction = "publish") {
  return Array.from({ length: count }, (_, index) =>
    customFixture({
      id: `skill-${index}`,
      user_permission: "OWNER",
      publish_action: publishAction,
    })
  );
}

let mockPermissions = ["manage:plugins"];
jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({
    isAdmin: mockPermissions.length > 0,
    permissions: mockPermissions,
    adminCapabilities: [],
  }),
}));
jest.mock("@/lib/settings/hooks", () => ({
  ...jest.requireActual("@/lib/settings/hooks"),
  useSettings: () => ({}),
}));
const mockUseShareableUsers = jest.fn((_params: { enabled?: boolean }) => ({
  data: [
    { id: "user-1", email: "subash@onyx.app" },
    { id: "user-2", email: "thomas@onyx.app" },
  ],
}));
const mockUseShareableGroups = jest.fn((_enabled?: boolean) => ({
  data: [{ id: 7, name: "Cash Kings" }],
}));
jest.mock("@/hooks/useShareableUsers", () => ({
  __esModule: true,
  default: (params: { enabled?: boolean }) => mockUseShareableUsers(params),
}));
jest.mock("@/hooks/useShareableGroups", () => ({
  __esModule: true,
  default: (enabled?: boolean) => mockUseShareableGroups(enabled),
}));
// Serves the Organization library's Default Access.
const mockFetchDefaultAccess = jest.fn();
jest.mock("@/lib/fetcher", () => ({
  ...jest.requireActual("@/lib/fetcher"),
  errorHandlingFetcher: (...args: unknown[]) => mockFetchDefaultAccess(...args),
}));

const HIDDEN_WARNING = (count: string) =>
  `After you apply, the selected skills are published, but ${count} hidden because Installation is Not available. Only people and groups with access, and groups with a more open install setting, can use the hidden skills. Published skills cannot be made private again. Only an organization-wide skill manager can delete them.`;
const PUBLISH_WARNING =
  "After you apply, everyone in the organization can use the selected skills. Published skills cannot be made private again. Only an organization-wide skill manager can delete them.";

function privateSkill(
  id: string,
  installation_policy: "AVAILABLE" | "NOT_AVAILABLE" | null
) {
  return customFixture({
    id,
    user_permission: "OWNER",
    public_permission: null,
    installation_policy,
  });
}

async function publish(user: ReturnType<typeof setupUser>) {
  await user.click(screen.getByRole("button", { name: "Who can access" }));
  fireEvent.click(
    screen.getByRole("option", { name: "Everyone in the organization" })
  );
}

/** The next Default Access load, which the test settles inside act. */
function nextDefaultAccess() {
  let settle!: {
    resolve: (value: unknown) => void;
    reject: (error: unknown) => void;
  };
  mockFetchDefaultAccess.mockReturnValueOnce(
    new Promise((resolve, reject) => {
      settle = { resolve, reject };
    })
  );
  return settle;
}

async function pickInstallation(name: RegExp) {
  const user = setupUser();
  await user.click(screen.getByRole("button", { name: "Installation" }));
  await user.click(screen.getByRole("option", { name }));
}

describe("BulkSkillSharingModal", () => {
  beforeEach(() => {
    // A load that never settles, unless the test settles it.
    mockFetchDefaultAccess.mockReset().mockReturnValue(new Promise(() => {}));
  });

  afterEach(() => {
    mockPermissions = ["manage:plugins"];
  });

  it.each<[PublishAction, string, boolean]>([
    [
      "publish",
      "After you apply, everyone in the organization can use the selected skills. Published skills cannot be made private again. Only an organization-wide skill manager can delete them.",
      true,
    ],
    [
      "review",
      "Each selected skill that is still private stays private until an admin approves its request. After approval, you cannot make it private again.",
      true,
    ],
    [
      "off",
      'An admin turned off publishing to the organization. Ask an admin to publish the selected skills. To apply your other changes, set "Who can access" to "Keep unchanged".',
      false,
    ],
  ])(
    "when the server says %s, a member who publishes sees what happens next",
    async (publishAction, description, canApply) => {
      mockPermissions = [];
      const user = setupUser();
      render(
        <BulkSkillSharingModal
          items={owned(2, publishAction)}
          open
          saving={false}
          onClose={jest.fn()}
          onSave={jest.fn()}
        />
      );
      await user.click(screen.getByRole("button", { name: "Who can access" }));
      fireEvent.click(
        screen.getByRole("option", { name: "Everyone in the organization" })
      );

      expect(await screen.findByText(description)).toBeInTheDocument();
      const apply = screen.getByRole("button", { name: "Apply to 2 skills" });
      if (canApply) expect(apply).toBeEnabled();
      else expect(apply).toBeDisabled();
    }
  );

  it.each<PublishAction>(["publish", "review", "off"])(
    "when the server says %s, already-published skills get no publish notice and can apply",
    async (publishAction) => {
      mockPermissions = [];
      const user = setupUser();
      render(
        <BulkSkillSharingModal
          items={owned(2, publishAction).map((item) => ({
            ...item,
            public_permission: "VIEWER" as const,
            published_version_number: 1,
          }))}
          open
          saving={false}
          onClose={jest.fn()}
          onSave={jest.fn()}
        />
      );
      await user.click(screen.getByRole("button", { name: "Who can access" }));
      fireEvent.click(
        screen.getByRole("option", { name: "Everyone in the organization" })
      );

      expect(
        screen.queryByText("Publishing cannot be undone")
      ).not.toBeInTheDocument();
      expect(
        screen.queryByText(/An admin turned off publishing/)
      ).not.toBeInTheDocument();
      expect(
        screen.getByRole("button", { name: "Apply to 2 skills" })
      ).toBeEnabled();
    }
  );

  it("says which private skills need review and which publish now", async () => {
    mockPermissions = [];
    const user = setupUser();
    render(
      <BulkSkillSharingModal
        items={[
          customFixture({
            id: "published",
            user_permission: "OWNER",
            published_version_number: 1,
            publish_action: "off",
          }),
          customFixture({
            id: "plain",
            user_permission: "OWNER",
            published_version_number: null,
            publish_action: "publish",
          }),
          customFixture({
            id: "hooks",
            user_permission: "OWNER",
            published_version_number: null,
            publish_action: "review",
          }),
        ]}
        open
        saving={false}
        onClose={jest.fn()}
        onSave={jest.fn()}
      />
    );
    await user.click(screen.getByRole("button", { name: "Who can access" }));
    fireEvent.click(
      screen.getByRole("option", { name: "Everyone in the organization" })
    );

    expect(
      await screen.findByText(
        "Skills that need review stay private until an admin approves them. The other skills publish now. Published skills cannot be made private again."
      )
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Apply to 3 skills" })
    ).toBeEnabled();
  });

  it("loads users and groups only while open", () => {
    const props = {
      items: owned(2),
      saving: false,
      onClose: jest.fn(),
      onSave: jest.fn(),
    };
    const { rerender } = render(
      <BulkSkillSharingModal open={false} {...props} />
    );
    expect(mockUseShareableUsers).toHaveBeenLastCalledWith(
      expect.objectContaining({ enabled: false })
    );
    expect(mockUseShareableGroups).toHaveBeenLastCalledWith(false);

    rerender(<BulkSkillSharingModal open {...props} />);
    expect(mockUseShareableUsers).toHaveBeenLastCalledWith(
      expect.objectContaining({ enabled: true })
    );
    expect(mockUseShareableGroups).toHaveBeenLastCalledWith(true);
  });
  it("shares all selected skills organization-wide without changing their installation policy", async () => {
    const user = setupUser();
    const onSave = jest.fn().mockResolvedValue(undefined);
    render(
      <BulkSkillSharingModal
        items={owned(80)}
        open
        saving={false}
        onClose={jest.fn()}
        onSave={onSave}
      />
    );
    expect(
      screen.getByRole("button", { name: "Apply to 80 skills" })
    ).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Who can access" }));
    // Publishing is one-way: bulk cannot make skills private.
    expect(
      screen.queryByRole("option", { name: "Invited people and groups" })
    ).not.toBeInTheDocument();
    fireEvent.click(
      screen.getByRole("option", { name: "Everyone in the organization" })
    );
    expect(
      await screen.findByText("Publishing cannot be undone")
    ).toBeInTheDocument();
    await user.click(
      screen.getByRole("button", { name: "Apply to 80 skills" })
    );
    await waitFor(() =>
      expect(onSave).toHaveBeenCalledWith({ public_permission: "VIEWER" })
    );
  });
  it("sets Not available for every selected skill", async () => {
    const user = setupUser();
    const onSave = jest.fn().mockResolvedValue(undefined);
    render(
      <BulkSkillSharingModal
        items={owned(2)}
        open
        saving={false}
        onClose={jest.fn()}
        onSave={onSave}
      />
    );
    await user.click(screen.getByRole("button", { name: "Installation" }));
    expect(
      screen.getByRole("option", { name: /^Default access/ })
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole("option", { name: /^Not available/ }));

    await user.click(screen.getByRole("button", { name: "Apply to 2 skills" }));
    await waitFor(() =>
      expect(onSave).toHaveBeenCalledWith({
        installation_policy: "NOT_AVAILABLE",
      })
    );
  });
  it("offers Not available for private skills only with a publish, and warns that it hides them", async () => {
    const user = setupUser();
    const items = owned(2).map((item) => ({
      ...item,
      public_permission: null,
    }));
    render(
      <BulkSkillSharingModal
        items={items}
        open
        saving={false}
        onClose={jest.fn()}
        onSave={jest.fn()}
      />
    );
    await user.click(screen.getByRole("button", { name: "Installation" }));
    expect(screen.getByRole("option", { name: /^Available/ })).toBeVisible();
    expect(
      screen.queryByRole("option", { name: /^Not available/ })
    ).not.toBeInTheDocument();
    await user.keyboard("{Escape}");

    await user.click(screen.getByRole("button", { name: "Who can access" }));
    fireEvent.click(
      screen.getByRole("option", { name: "Everyone in the organization" })
    );
    await user.click(screen.getByRole("button", { name: "Installation" }));
    fireEvent.click(screen.getByRole("option", { name: /^Not available/ }));
    expect(
      await screen.findByText(HIDDEN_WARNING("2 of them are"))
    ).toBeInTheDocument();
  });
  it("counts the skills that a publish hides, from their own setting or from Default Access", async () => {
    const defaultAccess = nextDefaultAccess();
    const user = setupUser();
    render(
      <BulkSkillSharingModal
        items={[
          privateSkill("kept-not-available", "NOT_AVAILABLE"),
          privateSkill("follows-default", null),
          privateSkill("available", "AVAILABLE"),
          customFixture({
            id: "published-hidden-by-default",
            user_permission: "OWNER",
            installation_policy: null,
            default_installation_policy: "NOT_AVAILABLE",
          }),
        ]}
        open
        saving={false}
        onClose={jest.fn()}
        onSave={jest.fn()}
      />
    );
    await act(async () =>
      defaultAccess.resolve({ installation_policy: "NOT_AVAILABLE" })
    );
    await publish(user);
    expect(screen.getByText(HIDDEN_WARNING("3 of them are"))).toBeVisible();

    await pickInstallation(/^Default access/);
    expect(screen.getByText(HIDDEN_WARNING("4 of them are"))).toBeVisible();

    await pickInstallation(/^Available/);
    expect(screen.getByText(PUBLISH_WARNING)).toBeVisible();
  });
  it("keeps the review notice when a member's publish needs review, even for hidden skills", async () => {
    mockPermissions = [];
    const user = setupUser();
    render(
      <BulkSkillSharingModal
        items={["a", "b"].map((id) => ({
          ...privateSkill(id, "NOT_AVAILABLE"),
          publish_action: "review" as const,
        }))}
        open
        saving={false}
        onClose={jest.fn()}
        onSave={jest.fn()}
      />
    );
    await publish(user);
    expect(
      await screen.findByText(
        "Each selected skill that is still private stays private until an admin approves its request. After approval, you cannot make it private again."
      )
    ).toBeVisible();
    expect(
      screen.queryByText(HIDDEN_WARNING("2 of them are"))
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Apply to 2 skills" })
    ).toBeEnabled();
  });

  it("waits for Default Access before a publish of a skill that follows it", async () => {
    const user = setupUser();
    render(
      <BulkSkillSharingModal
        items={[privateSkill("follows-default", null)]}
        open
        saving={false}
        onClose={jest.fn()}
        onSave={jest.fn()}
      />
    );
    await publish(user);
    expect(screen.getByText("Loading sharing details...")).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Apply to 1 skill" })
    ).toBeDisabled();

    await pickInstallation(/^Available/);
    expect(screen.getByText(PUBLISH_WARNING)).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Apply to 1 skill" })
    ).toBeEnabled();
  });
  it("shows an error with a retry when Default Access does not load", async () => {
    const failedLoad = nextDefaultAccess();
    const user = setupUser();
    render(
      <BulkSkillSharingModal
        items={[privateSkill("follows-default", null)]}
        open
        saving={false}
        onClose={jest.fn()}
        onSave={jest.fn()}
      />
    );
    await act(async () =>
      failedLoad.reject(new FetchError("Failed", 500, null))
    );
    await publish(user);
    expect(screen.getByText("Could not load Default Access.")).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Apply to 1 skill" })
    ).toBeDisabled();

    const retry = nextDefaultAccess();
    await user.click(screen.getByRole("button", { name: "Try again" }));
    await act(async () =>
      retry.resolve({ installation_policy: "NOT_AVAILABLE" })
    );
    expect(screen.getByText(HIDDEN_WARNING("1 of them is"))).toBeVisible();
    expect(
      screen.queryByText("Could not load Default Access.")
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Apply to 1 skill" })
    ).toBeEnabled();
  });
  it("keeps staged edits across a generic close and drops them on Cancel", async () => {
    const user = setupUser();
    const onClose = jest.fn();
    const props = {
      items: owned(2),
      saving: false,
      onClose,
      onSave: jest.fn(),
    };
    const { rerender } = render(<BulkSkillSharingModal open {...props} />);
    await user.click(screen.getByRole("button", { name: "Who can access" }));
    fireEvent.click(
      screen.getByRole("option", { name: "Everyone in the organization" })
    );
    await user.click(screen.getByRole("button", { name: "Close" }));
    expect(onClose).toHaveBeenCalled();
    onClose.mockClear();
    rerender(<BulkSkillSharingModal open={false} {...props} />);
    rerender(<BulkSkillSharingModal open {...props} />);
    expect(
      screen.getByRole("button", { name: "Apply to 2 skills" })
    ).toBeEnabled();
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(onClose).toHaveBeenCalled();
    rerender(<BulkSkillSharingModal open={false} {...props} />);
    rerender(<BulkSkillSharingModal open {...props} />);
    expect(
      screen.getByRole("button", { name: "Apply to 2 skills" })
    ).toBeDisabled();
  });
  it("drops a staged publish once the selection loses organization access", async () => {
    const user = setupUser();
    const onSave = jest.fn().mockResolvedValue(undefined);
    const props = {
      open: true,
      saving: false,
      onClose: jest.fn(),
      onSave,
    };
    const { rerender } = render(
      <BulkSkillSharingModal items={owned(2)} {...props} />
    );
    await user.click(screen.getByRole("button", { name: "Who can access" }));
    fireEvent.click(
      screen.getByRole("option", { name: "Everyone in the organization" })
    );
    rerender(
      <BulkSkillSharingModal
        items={[
          ...owned(1),
          customFixture({ id: "locked", content_locked: true }),
        ]}
        {...props}
      />
    );
    await user.type(
      screen.getByRole("combobox", { name: "Add users, groups, and accounts" }),
      "sub"
    );
    fireEvent.click(
      await screen.findByRole("option", { name: /subash@onyx\.app/ })
    );
    await user.click(screen.getByRole("button", { name: "Apply to 2 skills" }));
    await waitFor(() =>
      expect(onSave).toHaveBeenCalledWith({
        user_shares: [{ user_id: "user-1", permission: "VIEWER" }],
      })
    );
  });
  it("adds people picked from the suggestion list to every selected skill", async () => {
    const user = setupUser();
    const onSave = jest.fn().mockResolvedValue(undefined);
    render(
      <BulkSkillSharingModal
        items={owned(2)}
        open
        saving={false}
        onClose={jest.fn()}
        onSave={onSave}
      />
    );
    const search = screen.getByRole("combobox", {
      name: "Add users, groups, and accounts",
    });
    await user.type(search, "sub");
    expect(
      screen.queryByRole("option", { name: /thomas@onyx\.app/ })
    ).not.toBeInTheDocument();
    fireEvent.click(
      await screen.findByRole("option", { name: /subash@onyx\.app/ })
    );
    expect(search).toHaveValue("");
    await user.type(search, "cash");
    fireEvent.click(await screen.findByRole("option", { name: /Cash Kings/ }));
    await user.click(screen.getByRole("button", { name: "Apply to 2 skills" }));
    await waitFor(() =>
      expect(onSave).toHaveBeenCalledWith({
        user_shares: [{ user_id: "user-1", permission: "VIEWER" }],
        group_shares: [{ group_id: 7, permission: "VIEWER" }],
      })
    );
  });
});
