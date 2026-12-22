import {
  act,
  fireEvent,
  render,
  screen,
  setupUser,
  waitFor,
} from "@tests/setup/test-utils";
import ShareSkillModal from "@/sections/modals/skills/ShareSkillModal";
import { customFixture } from "@/lib/skills/__fixtures__/picker";
import { FetchError } from "@/lib/fetcher";

let mockIsAdmin = true;
let mockSharing: boolean | undefined = undefined;
const mockToast = { success: jest.fn(), info: jest.fn(), error: jest.fn() };
let mockIsManager = false;
const mockUpdateSkillShares = jest.fn();
const mockLoadSkill = jest.fn();
jest.mock("@/lib/fetcher", () => ({
  ...jest.requireActual("@/lib/fetcher"),
  errorHandlingFetcher: (...args: unknown[]) => mockLoadSkill(...args),
}));

jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({ isAdmin: mockIsAdmin, user: null }),
}));
jest.mock("@/lib/settings/hooks", () => ({
  useSettings: () => ({
    plugin_sharing: mockSharing,
  }),
}));
jest.mock("@opal/layouts", () => ({
  ...jest.requireActual("@opal/layouts"),
  toast: {
    success: (...args: unknown[]) => mockToast.success(...args),
    info: (...args: unknown[]) => mockToast.info(...args),
    error: (...args: unknown[]) => mockToast.error(...args),
  },
}));
jest.mock("@/lib/permissions/hooks", () => ({
  usePermissionAuthority: () => ({
    isGlobalHolder: mockIsAdmin || mockIsManager,
    isScopedManager: false,
  }),
}));
let mockUsers: { id: string; email: string }[] = [];
jest.mock("@/hooks/useShareableUsers", () => ({
  __esModule: true,
  default: () => ({ data: mockUsers }),
}));
let mockGroups: { id: number; name: string }[] = [];
let mockGroupsError: Error | undefined;
const mockRefreshGroups = jest.fn();
jest.mock("@/hooks/useShareableGroups", () => ({
  __esModule: true,
  default: () => ({
    data: mockGroups,
    error: mockGroupsError,
    refreshShareableGroups: mockRefreshGroups,
  }),
}));
const mockTransferSkillOwnership = jest.fn();
jest.mock("@/lib/skills/api", () => ({
  updatePluginShares: (...args: unknown[]) => mockUpdateSkillShares(...args),
  transferPluginOwnership: (...args: unknown[]) =>
    mockTransferSkillOwnership(...args),
  takenPluginName: jest.requireActual("@/lib/skills/api").takenPluginName,
}));

async function pickCompanySetting(name: RegExp) {
  await setupUser().click(
    await screen.findByRole("button", { name: "Installation" })
  );
  fireEvent.click(await screen.findByRole("option", { name }));
}

describe("ShareSkillModal", () => {
  beforeEach(() => {
    mockGroups = [];
    mockUsers = [];
    mockTransferSkillOwnership.mockReset();
    mockGroupsError = undefined;
    mockRefreshGroups.mockReset();
    mockIsAdmin = true;
    mockSharing = undefined;
    Object.values(mockToast).forEach((fn) => fn.mockReset());
    mockIsManager = false;
    mockLoadSkill
      .mockReset()
      .mockResolvedValue(customFixture({ user_permission: "OWNER" }));
    mockUpdateSkillShares.mockReset().mockResolvedValue({});
  });

  it("shows no owner row for an item with no owner that the user cannot assign", async () => {
    mockIsAdmin = false;
    mockLoadSkill.mockResolvedValue(
      customFixture({
        user_permission: "VIEWER",
        owner: null,
        ownership_vacant: true,
      })
    );
    render(
      <ShareSkillModal
        mode="edit"
        skillId="custom-1"
        fallbackTitle="custom-1"
        open
        onClose={jest.fn()}
        onSaved={jest.fn()}
      />
    );
    await screen.findByLabelText("Change sharing scope");
    expect(screen.queryByText("No active owner")).not.toBeInTheDocument();
    expect(screen.queryByText("Owner")).not.toBeInTheDocument();
  });

  it("drops a refused name after the user picks another recipient", async () => {
    mockUsers = [
      { id: "new-owner", email: "new@example.com" },
      { id: "other-owner", email: "other@example.com" },
    ];
    let refuse: (error: Error) => void = () => {};
    mockTransferSkillOwnership.mockReturnValueOnce(
      new Promise((_resolve, reject) => {
        refuse = reject;
      })
    );
    const user = setupUser();
    render(
      <ShareSkillModal
        mode="edit"
        skillId="custom-1"
        fallbackTitle="custom-1"
        open
        onClose={jest.fn()}
        onSaved={jest.fn()}
      />
    );
    await user.click(
      await screen.findByRole("button", { name: "Transfer Ownership" })
    );
    await user.type(screen.getByRole("combobox"), "new@");
    fireEvent.click(
      await screen.findByRole("option", { name: /new@example.com/ })
    );
    await user.click(screen.getByRole("button", { name: "Transfer" }));
    await user.clear(screen.getByRole("combobox"));
    await user.type(screen.getByRole("combobox"), "other@");
    fireEvent.click(
      await screen.findByRole("option", { name: /other@example.com/ })
    );
    await act(async () => {
      refuse(
        new FetchError("Taken", 409, {
          error_code: "CONFLICT",
          taken_name: "demo-skill",
        })
      );
    });

    expect(
      screen.queryByText("demo-skill is already in use. Pick a different name.")
    ).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Transfer" })).toBeEnabled();
  });

  it("asks for another name when the new owner already holds the name", async () => {
    mockUsers = [{ id: "new-owner", email: "new@example.com" }];
    mockTransferSkillOwnership
      .mockRejectedValueOnce(
        new FetchError(
          "The new owner already has a skill named 'demo-skill'. Pick a different name.",
          409,
          { error_code: "CONFLICT", taken_name: "demo-skill" }
        )
      )
      .mockResolvedValueOnce({});
    const onSaved = jest.fn();
    const user = setupUser();
    render(
      <ShareSkillModal
        mode="edit"
        skillId="custom-1"
        fallbackTitle="custom-1"
        open
        onClose={jest.fn()}
        onSaved={onSaved}
      />
    );
    await user.click(
      await screen.findByRole("button", { name: "Transfer Ownership" })
    );
    await user.type(screen.getByRole("combobox"), "new@");
    fireEvent.click(
      await screen.findByRole("option", { name: /new@example.com/ })
    );
    await user.click(screen.getByRole("button", { name: "Transfer" }));

    expect(
      await screen.findByText(
        "demo-skill is already in use. Pick a different name."
      )
    ).toBeInTheDocument();
    expect(mockToast.error).not.toHaveBeenCalled();
    const transfer = screen.getByRole("button", { name: "Transfer" });
    expect(transfer).toBeDisabled();

    const name = screen.getByRole("textbox", { name: "Name" });
    await user.clear(name);
    await user.type(name, "demo-skill-new");
    expect(transfer).toBeEnabled();
    await user.click(transfer);

    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(mockTransferSkillOwnership).toHaveBeenNthCalledWith(1, "custom-1", {
      new_owner_user_id: "new-owner",
    });
    expect(mockTransferSkillOwnership).toHaveBeenNthCalledWith(2, "custom-1", {
      new_owner_user_id: "new-owner",
      name: "demo-skill-new",
    });
  });

  it("saves shares of a synced skill without publish or transfer", async () => {
    mockIsAdmin = false;
    mockLoadSkill.mockResolvedValue(
      customFixture({
        user_permission: "OWNER",
        public_permission: null,
        content_locked: true,
        user_shares: [
          {
            user: { id: "invitee", email: "invitee@example.com" },
            permission: "VIEWER",
          },
        ],
      })
    );
    const user = setupUser();
    render(
      <ShareSkillModal
        mode="edit"
        skillId="custom-1"
        fallbackTitle="custom-1"
        open
        onClose={jest.fn()}
        onSaved={jest.fn()}
      />
    );
    expect(
      await screen.findByText(
        "This plugin syncs from GitHub, so you change it in GitHub."
      )
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /transfer ownership/i })
    ).not.toBeInTheDocument();
    await user.click(
      screen.getByRole("button", {
        name: "Update access for invitee@example.com",
      })
    );
    fireEvent.click(
      await screen.findByRole("option", { name: "Remove Access" })
    );
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(mockUpdateSkillShares).toHaveBeenCalledWith("custom-1", {
        user_shares: [],
      })
    );
  });

  it("saves an admin's installation policy without changing sharing", async () => {
    const user = setupUser();
    render(
      <ShareSkillModal
        mode="edit"
        skillId="custom-1"
        fallbackTitle="custom-1"
        open
        onClose={jest.fn()}
        onSaved={jest.fn()}
      />
    );
    await screen.findByLabelText("Change sharing scope");
    expect(
      screen.getByRole("table", { name: "People with access" })
    ).toBeInTheDocument();
    expect(
      screen.getByPlaceholderText("Add users, groups, and accounts")
    ).toBeInTheDocument();
    await pickCompanySetting(/^On by default/);
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(mockUpdateSkillShares).toHaveBeenCalledWith("custom-1", {
        installation_policy: "DEFAULT",
      })
    );
  });

  it("loads full sharing details and leaves unchanged shares out of the save", async () => {
    const user = setupUser();
    mockLoadSkill.mockResolvedValue(
      customFixture({
        user_permission: "OWNER",
        user_shares: [
          {
            user: { id: "invited-user", email: "invited@example.com" },
            permission: "VIEWER",
          },
        ],
      })
    );
    render(
      <ShareSkillModal
        mode="edit"
        skillId="custom-1"
        fallbackTitle="custom-1"
        open
        onClose={jest.fn()}
        onSaved={jest.fn()}
      />
    );
    await pickCompanySetting(/^Required/);
    expect(mockLoadSkill).toHaveBeenCalledWith("/api/plugins/custom-1/share");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(mockUpdateSkillShares).toHaveBeenCalledWith("custom-1", {
        installation_policy: "REQUIRED",
      })
    );
  });

  it("lets non-admin editors save invitations without changing organization access", async () => {
    mockIsAdmin = false;
    mockLoadSkill.mockResolvedValue(
      customFixture({
        user_permission: "EDITOR",
        public_permission: null,
        user_shares: [
          {
            user: { id: "invitee", email: "invitee@example.com" },
            permission: "VIEWER",
          },
        ],
      })
    );
    const user = setupUser();
    render(
      <ShareSkillModal
        mode="edit"
        skillId="custom-1"
        fallbackTitle="custom-1"
        open
        onClose={jest.fn()}
        onSaved={jest.fn()}
      />
    );
    await screen.findByText("invitee@example.com");
    await user.click(
      screen.getByRole("button", {
        name: "Update access for invitee@example.com",
      })
    );
    fireEvent.click(
      await screen.findByRole("option", { name: "Remove Access" })
    );
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(mockUpdateSkillShares).toHaveBeenCalledWith("custom-1", {
        user_shares: [],
      })
    );
  });

  it("lets owners revoke public user and group editors", async () => {
    const user = setupUser();
    mockGroups = [{ id: 42, name: "Editors" }];
    mockLoadSkill.mockResolvedValue(
      customFixture({
        user_permission: "OWNER",
        public_permission: "VIEWER",
        user_shares: [
          {
            user: { id: "editor", email: "editor@example.com" },
            permission: "EDITOR",
          },
        ],
        group_shares: [
          { group_id: 42, group_name: "Editors", permission: "EDITOR" },
        ],
      })
    );
    render(
      <ShareSkillModal
        mode="edit"
        skillId="custom-1"
        fallbackTitle="custom-1"
        open
        onClose={jest.fn()}
        onSaved={jest.fn()}
      />
    );
    await screen.findByRole("table", { name: "People with access" });
    for (const name of ["editor@example.com", "Editors"]) {
      await user.click(
        screen.getByRole("button", { name: `Update access for ${name}` })
      );
      fireEvent.click(
        await screen.findByRole("option", { name: "Remove Access" })
      );
    }
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(mockUpdateSkillShares).toHaveBeenCalledWith(
        "custom-1",
        expect.objectContaining({
          user_shares: [],
          group_shares: [],
        })
      )
    );
  });

  it("shows a group share the user cannot manage but does not let them change it", async () => {
    const user = setupUser();
    mockGroups = [];
    mockLoadSkill.mockResolvedValue(
      customFixture({
        user_permission: "OWNER",
        public_permission: "VIEWER",
        group_shares: [
          { group_id: 42, group_name: "Editors", permission: "EDITOR" },
        ],
      })
    );
    render(
      <ShareSkillModal
        mode="edit"
        skillId="custom-1"
        fallbackTitle="custom-1"
        open
        onClose={jest.fn()}
        onSaved={jest.fn()}
      />
    );
    await screen.findByRole("table", { name: "People with access" });
    // The menu offers only the group's install setting, not its share.
    await user.click(
      screen.getByRole("button", { name: "Update access for Editors" })
    );
    expect(
      await screen.findByRole("option", { name: /^Required/ })
    ).toBeInTheDocument();
    expect(screen.queryByRole("option", { name: "Can edit" })).toBeNull();
    expect(screen.queryByRole("option", { name: "Remove Access" })).toBeNull();
  });

  it("locks every group share while one is outside the user's scope", async () => {
    const user = setupUser();
    mockIsAdmin = false;
    mockGroups = [{ id: 7, name: "Design" }];
    mockLoadSkill.mockResolvedValue(
      customFixture({
        user_permission: "OWNER",
        public_permission: "VIEWER",
        group_shares: [
          { group_id: 42, group_name: "Editors", permission: "EDITOR" },
          { group_id: 7, group_name: "Design", permission: "VIEWER" },
        ],
      })
    );
    render(
      <ShareSkillModal
        mode="edit"
        skillId="custom-1"
        fallbackTitle="custom-1"
        open
        onClose={jest.fn()}
        onSaved={jest.fn()}
      />
    );
    await screen.findByRole("table", { name: "People with access" });
    // A locked share shows its level as static text, not a menu.
    expect(screen.getByLabelText("Update access for Design")).toBeVisible();
    expect(
      screen.queryByRole("button", { name: "Update access for Design" })
    ).not.toBeInTheDocument();
    expect(
      screen.getByText(/shared with a group you do not manage/)
    ).toBeInTheDocument();
  });

  it("retries loading groups without losing a staged installation setting", async () => {
    const user = setupUser();
    const onClose = jest.fn();
    mockGroupsError = new Error("failed");
    mockLoadSkill.mockResolvedValue(
      customFixture({
        user_permission: "OWNER",
        public_permission: "VIEWER",
        group_shares: [
          { group_id: 42, group_name: "Editors", permission: "EDITOR" },
        ],
      })
    );
    const modal = () => (
      <ShareSkillModal
        mode="edit"
        skillId="custom-1"
        fallbackTitle="custom-1"
        open
        onClose={onClose}
        onSaved={jest.fn()}
      />
    );
    const { rerender } = render(modal());
    mockRefreshGroups.mockImplementation(() => {
      mockGroupsError = undefined;
      mockGroups = [{ id: 42, name: "Editors" }];
      rerender(modal());
    });
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Onyx could not load your groups"
    );
    await pickCompanySetting(/^Required/);
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(mockRefreshGroups).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Update access for Editors" })
    ).toBeEnabled();
    expect(onClose).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(mockUpdateSkillShares).toHaveBeenCalledWith("custom-1", {
        installation_policy: "REQUIRED",
      })
    );
  });

  it("lets a non-admin editor with organization-wide manage:plugins publish", async () => {
    mockIsAdmin = false;
    mockIsManager = true;
    mockLoadSkill.mockResolvedValue(
      customFixture({ user_permission: "EDITOR", public_permission: null })
    );
    render(
      <ShareSkillModal
        mode="edit"
        skillId="custom-1"
        fallbackTitle="custom-1"
        open
        onClose={jest.fn()}
        onSaved={jest.fn()}
      />
    );
    expect(
      await screen.findByRole("button", { name: "Change sharing scope" })
    ).toBeEnabled();
  });

  it("shows a published skill as Organization with no way to make it private", async () => {
    mockLoadSkill.mockResolvedValue(
      customFixture({ user_permission: "OWNER", public_permission: "VIEWER" })
    );
    render(
      <ShareSkillModal
        mode="edit"
        skillId="custom-1"
        fallbackTitle="custom-1"
        open
        onClose={jest.fn()}
        onSaved={jest.fn()}
      />
    );
    expect(
      await screen.findByText("Anyone in your organization")
    ).toBeInTheDocument();
    expect(
      screen.getByText(
        "Published. Everyone in the organization can use this skill."
      )
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Change sharing scope" })
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText("Publishing cannot be undone")
    ).not.toBeInTheDocument();
  });

  it("warns that publishing cannot be undone before a private skill is published", async () => {
    mockLoadSkill.mockResolvedValue(
      customFixture({ user_permission: "OWNER", public_permission: null })
    );
    const user = setupUser();
    render(
      <ShareSkillModal
        mode="edit"
        skillId="custom-1"
        fallbackTitle="custom-1"
        open
        onClose={jest.fn()}
        onSaved={jest.fn()}
      />
    );
    await user.click(
      await screen.findByRole("button", { name: "Change sharing scope" })
    );
    expect(
      screen.queryByText("Publishing cannot be undone")
    ).not.toBeInTheDocument();
    fireEvent.click(
      screen.getByRole("option", { name: "Anyone in your organization" })
    );
    expect(
      await screen.findByText("Publishing cannot be undone")
    ).toBeInTheDocument();
    expect(
      screen.getByText(
        "Everyone in the organization can use this skill after you publish it."
      )
    ).toBeInTheDocument();
    expect(screen.queryByText(/^Published\./)).not.toBeInTheDocument();
    // The warning does not repeat the row's "after you publish it".
    expect(
      screen.queryByText(/After you publish this skill/)
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Change organization permission" })
    ).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(mockUpdateSkillShares).toHaveBeenCalledWith(
        "custom-1",
        expect.objectContaining({ public_permission: "VIEWER" })
      )
    );
  });

  it("offers Not available only for a skill that is or will be published", async () => {
    mockLoadSkill.mockResolvedValue(
      customFixture({
        user_permission: "OWNER",
        public_permission: null,
        installation_policy: null,
      })
    );
    const user = setupUser();
    render(
      <ShareSkillModal
        mode="edit"
        skillId="custom-1"
        fallbackTitle="custom-1"
        open
        onClose={jest.fn()}
        onSaved={jest.fn()}
      />
    );
    await user.click(
      await screen.findByRole("button", { name: "Installation" })
    );
    expect(
      await screen.findByRole("option", { name: /^Available/ })
    ).toBeVisible();
    expect(
      screen.queryByRole("option", { name: /^Not available/ })
    ).not.toBeInTheDocument();
    await user.keyboard("{Escape}");

    await user.click(
      screen.getByRole("button", { name: "Change sharing scope" })
    );
    fireEvent.click(
      screen.getByRole("option", { name: "Anyone in your organization" })
    );
    await pickCompanySetting(/^Not available/);
    expect(
      screen.getByRole("button", { name: "Installation" })
    ).toHaveTextContent(/^Not available$/);
  });

  it("keeps a stored Not available on a private skill visible", async () => {
    mockLoadSkill.mockResolvedValue(
      customFixture({
        user_permission: "OWNER",
        public_permission: null,
        installation_policy: "NOT_AVAILABLE",
      })
    );
    render(
      <ShareSkillModal
        mode="edit"
        skillId="custom-1"
        fallbackTitle="custom-1"
        open
        onClose={jest.fn()}
        onSaved={jest.fn()}
      />
    );
    expect(
      await screen.findByRole("button", { name: "Installation" })
    ).toHaveTextContent(/^Not available$/);
    expect(
      screen.getByText("Only the people with access can use it.")
    ).toBeInTheDocument();
  });

  it("shows a published skill that is Not available as hidden from the organization", async () => {
    mockIsAdmin = false;
    mockLoadSkill.mockResolvedValue(
      customFixture({
        user_permission: "OWNER",
        public_permission: "VIEWER",
        installation_policy: null,
        default_installation_policy: "NOT_AVAILABLE",
      })
    );
    render(
      <ShareSkillModal
        mode="edit"
        skillId="custom-1"
        fallbackTitle="custom-1"
        open
        onClose={jest.fn()}
        onSaved={jest.fn()}
      />
    );
    expect(
      await screen.findByText("Anyone in your organization")
    ).toBeInTheDocument();
    expect(
      screen.getByText(
        "Hidden from the organization: Installation is Not available. Only people and groups with access, and groups with a more open install setting, can use this skill."
      )
    ).toBeInTheDocument();
    expect(
      screen.queryByText(
        "Published. Everyone in the organization can use this skill."
      )
    ).not.toBeInTheDocument();
  });

  it("updates General access when an admin makes a published skill Not available", async () => {
    mockLoadSkill.mockResolvedValue(
      customFixture({ user_permission: "OWNER", public_permission: "VIEWER" })
    );
    render(
      <ShareSkillModal
        mode="edit"
        skillId="custom-1"
        fallbackTitle="custom-1"
        open
        onClose={jest.fn()}
        onSaved={jest.fn()}
      />
    );
    expect(
      await screen.findByText(
        "Published. Everyone in the organization can use this skill."
      )
    ).toBeInTheDocument();
    await pickCompanySetting(/^Not available/);
    expect(
      screen.getByText(
        "Hidden from the organization: Installation is Not available. Only people and groups with access, and groups with a more open install setting, can use this skill."
      )
    ).toBeInTheDocument();
  });

  it("shows that a publish under a Not available Default Access hides the skill", async () => {
    mockLoadSkill.mockImplementation((url: string) =>
      Promise.resolve(
        url === "/api/plugins/organization-library/default-access"
          ? { installation_policy: "NOT_AVAILABLE" }
          : customFixture({
              user_permission: "OWNER",
              public_permission: null,
              installation_policy: null,
              default_installation_policy: "AVAILABLE",
            })
      )
    );
    const user = setupUser();
    render(
      <ShareSkillModal
        mode="edit"
        skillId="custom-1"
        fallbackTitle="custom-1"
        open
        onClose={jest.fn()}
        onSaved={jest.fn()}
      />
    );
    expect(
      await screen.findByRole("button", { name: "Installation" })
    ).toHaveTextContent("Default (Available)");
    await user.click(
      screen.getByRole("button", { name: "Change sharing scope" })
    );
    fireEvent.click(
      screen.getByRole("option", { name: "Anyone in your organization" })
    );
    expect(
      await screen.findByText(
        "Hidden from the organization: Installation is Not available. Only people and groups with access, and groups with a more open install setting, can use this skill."
      )
    ).toBeInTheDocument();
    expect(
      screen.getByText(
        "You cannot make this skill private again. Only an organization-wide skill manager can delete it."
      )
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Installation" })
    ).toHaveTextContent("Default (Not available)");

    await pickCompanySetting(/^Available/);
    expect(
      screen.getByText(
        "Everyone in the organization can use this skill after you publish it."
      )
    ).toBeInTheDocument();
    expect(
      screen.queryByText(/^Hidden from the organization/)
    ).not.toBeInTheDocument();
  });

  it("waits for Default Access before it publishes a skill with no own setting", async () => {
    mockLoadSkill.mockImplementation((url: string) =>
      url === "/api/plugins/organization-library/default-access"
        ? new Promise(() => {})
        : Promise.resolve(
            customFixture({
              user_permission: "OWNER",
              public_permission: null,
              installation_policy: null,
            })
          )
    );
    const user = setupUser();
    render(
      <ShareSkillModal
        mode="edit"
        skillId="custom-1"
        fallbackTitle="custom-1"
        open
        onClose={jest.fn()}
        onSaved={jest.fn()}
      />
    );
    await user.click(
      await screen.findByRole("button", { name: "Change sharing scope" })
    );
    fireEvent.click(
      screen.getByRole("option", { name: "Anyone in your organization" })
    );
    expect(
      await screen.findAllByText("Loading sharing details...")
    ).not.toHaveLength(0);
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();

    await pickCompanySetting(/^Available/);
    expect(
      screen.queryByText("Loading sharing details...")
    ).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();
  });

  it("shows an error with a retry when Default Access does not load", async () => {
    let defaultAccess: Promise<unknown> = Promise.reject(
      new FetchError("Failed", 500, null)
    );
    defaultAccess.catch(() => {});
    mockLoadSkill.mockImplementation((url: string) =>
      url === "/api/plugins/organization-library/default-access"
        ? defaultAccess
        : Promise.resolve(
            customFixture({
              user_permission: "OWNER",
              public_permission: null,
              installation_policy: null,
            })
          )
    );
    const user = setupUser();
    render(
      <ShareSkillModal
        mode="edit"
        skillId="custom-1"
        fallbackTitle="custom-1"
        open
        onClose={jest.fn()}
        onSaved={jest.fn()}
      />
    );
    await user.click(
      await screen.findByRole("button", { name: "Change sharing scope" })
    );
    fireEvent.click(
      screen.getByRole("option", { name: "Anyone in your organization" })
    );
    expect(
      await screen.findByText("Could not load Default Access.")
    ).toBeInTheDocument();
    expect(
      screen.getByText(
        "A publish follows Default Access, and Onyx cannot load it. Choose an Installation setting, or try again."
      )
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();

    defaultAccess = Promise.resolve({ installation_policy: "NOT_AVAILABLE" });
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(
      await screen.findByText(
        "Hidden from the organization: Installation is Not available. Only people and groups with access, and groups with a more open install setting, can use this skill."
      )
    ).toBeInTheDocument();
    expect(
      screen.queryByText("Could not load Default Access.")
    ).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();
  });

  it.each([
    ["publish", "Move custom-1 to your organization", "Move to organization"],
    [
      "review",
      "Request custom-1 for your organization",
      "Request for organization",
    ],
  ] as const)(
    "labels the confirm button like the title when it opens toward the organization (%s)",
    async (publishAction, title, confirmLabel) => {
      mockLoadSkill.mockResolvedValue(
        customFixture({
          id: "custom-1",
          name: "custom-1",
          user_permission: "OWNER",
          public_permission: null,
          publish_action: publishAction,
        })
      );
      render(
        <ShareSkillModal
          mode="edit"
          skillId="custom-1"
          fallbackTitle="custom-1"
          open
          onClose={jest.fn()}
          onSaved={jest.fn()}
          toOrganization
        />
      );
      expect(
        await screen.findByRole("dialog", { name: title })
      ).toBeInTheDocument();
      expect(
        screen.getByRole("button", { name: confirmLabel })
      ).toBeInTheDocument();
      expect(
        screen.queryByRole("button", { name: "Save" })
      ).not.toBeInTheDocument();
    }
  );

  it("tells a non-admin author when the server says a publish needs review", async () => {
    mockIsAdmin = false;
    mockLoadSkill.mockResolvedValue(
      customFixture({
        user_permission: "OWNER",
        public_permission: null,
        publish_action: "review",
      })
    );
    mockUpdateSkillShares.mockResolvedValue(
      customFixture({
        user_permission: "OWNER",
        public_permission: null,
        pending_version_number: 1,
      })
    );
    const user = setupUser();
    render(
      <ShareSkillModal
        mode="edit"
        skillId="custom-1"
        fallbackTitle="custom-1"
        open
        onClose={jest.fn()}
        onSaved={jest.fn()}
      />
    );
    await user.click(
      await screen.findByRole("button", { name: "Change sharing scope" })
    );
    fireEvent.click(
      screen.getByRole("option", { name: "Anyone in your organization" })
    );
    expect(
      await screen.findByText(/stays private until an admin approves/)
    ).toBeInTheDocument();
    expect(
      screen.getByText(
        "Everyone in the organization can use this skill after an admin approves it."
      )
    ).toBeInTheDocument();
    expect(screen.queryByText(/^Published\./)).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(mockToast.info).toHaveBeenCalledWith(
        "Your publish request went to an admin for review."
      )
    );
    expect(mockToast.success).not.toHaveBeenCalled();
  });

  it("shows a pending publish request when the dialog opens again", async () => {
    mockIsAdmin = false;
    mockLoadSkill.mockResolvedValue(
      customFixture({
        user_permission: "OWNER",
        public_permission: null,
        pending_version_number: 1,
      })
    );
    render(
      <ShareSkillModal
        mode="edit"
        skillId="custom-1"
        fallbackTitle="custom-1"
        open
        onClose={jest.fn()}
        onSaved={jest.fn()}
      />
    );
    expect(
      await screen.findByText("Waiting for admin review")
    ).toBeInTheDocument();
    expect(
      screen.getByText(
        "An admin is reviewing the request to publish v1 to the organization. Until then, it stays private."
      )
    ).toBeInTheDocument();
  });

  it("shows no review notice when the server publishes at once", async () => {
    mockIsAdmin = false;
    mockIsManager = true;
    mockLoadSkill.mockResolvedValue(
      customFixture({ user_permission: "OWNER", public_permission: null })
    );
    const user = setupUser();
    render(
      <ShareSkillModal
        mode="edit"
        skillId="custom-1"
        fallbackTitle="custom-1"
        open
        onClose={jest.fn()}
        onSaved={jest.fn()}
      />
    );
    await user.click(
      await screen.findByRole("button", { name: "Change sharing scope" })
    );
    fireEvent.click(
      screen.getByRole("option", { name: "Anyone in your organization" })
    );
    expect(
      await screen.findByText("Publishing cannot be undone")
    ).toBeInTheDocument();
    expect(
      screen.queryByText(/stays private until an admin approves/)
    ).not.toBeInTheDocument();
  });

  it("blocks a publish when the server says publishing is off", async () => {
    mockIsAdmin = false;
    mockLoadSkill.mockResolvedValue(
      customFixture({
        user_permission: "OWNER",
        public_permission: null,
        publish_action: "off",
      })
    );
    const user = setupUser();
    render(
      <ShareSkillModal
        mode="edit"
        skillId="custom-1"
        fallbackTitle="custom-1"
        open
        onClose={jest.fn()}
        onSaved={jest.fn()}
      />
    );
    await user.click(
      await screen.findByRole("button", { name: "Change sharing scope" })
    );
    fireEvent.click(
      screen.getByRole("option", { name: "Anyone in your organization" })
    );
    expect(
      await screen.findByText("Publishing is turned off")
    ).toBeInTheDocument();
    expect(
      screen.queryByText("Publishing cannot be undone")
    ).not.toBeInTheDocument();
    // The skill cannot be published, so it stays with the people with access.
    expect(
      screen.getByText("Only the people with access can use it.")
    ).toBeInTheDocument();
    expect(screen.queryByText(/after you publish it/)).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    expect(mockUpdateSkillShares).not.toHaveBeenCalled();
  });

  it("says a new skill needs review when the server says so", async () => {
    mockIsAdmin = false;
    mockLoadSkill.mockImplementation(async (url: string) =>
      url === "/api/plugins"
        ? { builtins: [], customs: [], publish_action: "review" }
        : customFixture({ user_permission: "OWNER" })
    );
    render(
      <ShareSkillModal
        mode="create"
        draft={customFixture({ user_permission: "OWNER" })}
        onSaveDraft={jest.fn()}
        open
        onClose={jest.fn()}
      />
    );

    expect(
      await screen.findByText(/stays private until an admin approves/)
    ).toBeInTheDocument();
  });

  it("explains a failed check of what a new skill's publish does and retries it", async () => {
    mockIsAdmin = false;
    const user = setupUser();
    mockLoadSkill
      .mockRejectedValueOnce(new Error("unavailable"))
      .mockResolvedValue({
        builtins: [],
        customs: [],
        publish_action: "review",
      });
    render(
      <ShareSkillModal
        mode="create"
        draft={customFixture({ user_permission: "OWNER" })}
        onSaveDraft={jest.fn()}
        open
        onClose={jest.fn()}
      />
    );

    expect(
      await screen.findByText(/could not check what a publish does/)
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();

    await user.click(screen.getByRole("button", { name: "Try again" }));

    expect(
      await screen.findByText(/stays private until an admin approves/)
    ).toBeInTheDocument();
    expect(
      screen.queryByText(/could not check what a publish does/)
    ).not.toBeInTheDocument();
  });

  it("keeps creation settings local until the skill is created", async () => {
    const user = setupUser();
    const onSaveDraft = jest.fn();
    render(
      <ShareSkillModal
        mode="create"
        draft={customFixture({ user_permission: "OWNER" })}
        open
        onClose={jest.fn()}
        onSaveDraft={onSaveDraft}
      />
    );
    await pickCompanySetting(/^Required/);
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(onSaveDraft).toHaveBeenCalledWith(
      expect.objectContaining({
        installation_policy: "REQUIRED",
        public_permission: "VIEWER",
      })
    );
    expect(mockUpdateSkillShares).not.toHaveBeenCalled();
  });

  it("does not offer installation policies to non-admin owners", async () => {
    mockIsAdmin = false;
    render(
      <ShareSkillModal
        mode="create"
        draft={customFixture({ user_permission: "OWNER" })}
        onSaveDraft={jest.fn()}
        open
        onClose={jest.fn()}
      />
    );
    expect(
      await screen.findByText("Publishing cannot be undone")
    ).toBeInTheDocument();
    expect(screen.queryByLabelText("Installation")).not.toBeInTheDocument();
  });

  it("saves installation policies for invited people and groups", async () => {
    const user = setupUser();
    mockLoadSkill.mockResolvedValue(
      customFixture({ user_permission: "OWNER", public_permission: null })
    );
    render(
      <ShareSkillModal
        mode="edit"
        skillId="custom-1"
        fallbackTitle="custom-1"
        open
        onClose={jest.fn()}
        onSaved={jest.fn()}
      />
    );
    expect(
      await screen.findByRole("button", { name: "Installation" })
    ).toBeInTheDocument();
    expect(
      screen.getByRole("table", { name: "People with access" })
    ).toBeInTheDocument();
    await pickCompanySetting(/^Required/);
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(mockUpdateSkillShares).toHaveBeenCalledWith("custom-1", {
        installation_policy: "REQUIRED",
      })
    );
  });

  it("sends an explicit Available under a Not available default", async () => {
    const user = setupUser();
    mockLoadSkill.mockResolvedValue(
      customFixture({
        user_permission: "OWNER",
        installation_policy: null,
        default_installation_policy: "NOT_AVAILABLE",
      })
    );
    render(
      <ShareSkillModal
        mode="edit"
        skillId="custom-1"
        fallbackTitle="custom-1"
        open
        onClose={jest.fn()}
        onSaved={jest.fn()}
      />
    );
    expect(
      await screen.findByRole("button", { name: "Installation" })
    ).toHaveTextContent("Default (Not available)");
    await pickCompanySetting(/^Available/);
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(mockUpdateSkillShares).toHaveBeenCalledWith(
        "custom-1",
        expect.objectContaining({ installation_policy: "AVAILABLE" })
      )
    );
  });

  it("sends null when an admin picks Default access", async () => {
    const user = setupUser();
    render(
      <ShareSkillModal
        mode="edit"
        skillId="custom-1"
        fallbackTitle="custom-1"
        open
        onClose={jest.fn()}
        onSaved={jest.fn()}
      />
    );
    await pickCompanySetting(/^Default access/);
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(mockUpdateSkillShares).toHaveBeenCalledWith(
        "custom-1",
        expect.objectContaining({ installation_policy: null })
      )
    );
  });

  it("saves changed group settings and leaves the unchanged company setting out", async () => {
    const user = setupUser();
    mockGroups = [
      { id: 3, name: "Design" },
      { id: 4, name: "Ops" },
      { id: 5, name: "Sales" },
    ];
    mockLoadSkill.mockResolvedValue(
      customFixture({
        user_permission: "OWNER",
        installation_policy: null,
        default_installation_policy: "AVAILABLE",
        group_shares: [
          { group_id: 3, group_name: "Design", permission: "VIEWER" },
        ],
        group_summaries: [
          {
            group_id: 3,
            group_name: "Design",
            permission: "VIEWER",
            installation_policy: null,
          },
          {
            group_id: 4,
            group_name: "Ops",
            permission: null,
            installation_policy: "REQUIRED",
          },
        ],
      })
    );
    render(
      <ShareSkillModal
        mode="edit"
        skillId="custom-1"
        fallbackTitle="custom-1"
        open
        onClose={jest.fn()}
        onSaved={jest.fn()}
      />
    );
    expect(
      await screen.findByRole("button", { name: "Setting for Ops" })
    ).toHaveTextContent("Required");
    // A shared group's install setting is in its access menu.
    expect(screen.getByText("Install: Same as everyone")).toBeInTheDocument();
    await user.click(
      screen.getByRole("button", { name: "Update access for Design" })
    );
    expect(screen.queryByRole("option", { name: "Remove Design" })).toBeNull();
    fireEvent.click(await screen.findByRole("option", { name: /^Available/ }));
    expect(screen.getByText("Install: Available")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Setting for Ops" }));
    fireEvent.click(await screen.findByRole("option", { name: "Remove Ops" }));

    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(mockUpdateSkillShares).toHaveBeenCalled());
    const payload = mockUpdateSkillShares.mock.calls[0][1];
    expect(payload.installation_policy).toBeUndefined();
    expect(payload.group_settings).toEqual([
      { group_id: 3, installation_policy: "AVAILABLE" },
      { group_id: 4, installation_policy: null },
    ]);
  });

  it("Not available on a shared group removes its share", async () => {
    const user = setupUser();
    mockGroups = [{ id: 3, name: "Design" }];
    mockLoadSkill.mockResolvedValue(
      customFixture({
        user_permission: "OWNER",
        public_permission: null,
        installation_policy: null,
        default_installation_policy: "AVAILABLE",
        group_shares: [
          { group_id: 3, group_name: "Design", permission: "VIEWER" },
        ],
        group_summaries: [
          {
            group_id: 3,
            group_name: "Design",
            permission: "VIEWER",
            installation_policy: null,
          },
        ],
      })
    );
    render(
      <ShareSkillModal
        mode="edit"
        skillId="custom-1"
        fallbackTitle="custom-1"
        open
        onClose={jest.fn()}
        onSaved={jest.fn()}
      />
    );
    await user.click(
      await screen.findByRole("button", { name: "Update access for Design" })
    );
    fireEvent.click(
      await screen.findByRole("option", { name: /^Not available/ })
    );
    // The row stays, as a group setting only.
    expect(screen.getByText("Group setting only")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(mockUpdateSkillShares).toHaveBeenCalled());
    const payload = mockUpdateSkillShares.mock.calls[0][1];
    expect(payload.group_shares).toEqual([]);
    expect(payload.group_settings).toEqual([
      { group_id: 3, installation_policy: "NOT_AVAILABLE" },
    ]);
  });

  it("shows a group whose share the dialog removes as a setting-only row", async () => {
    const user = setupUser();
    mockGroups = [{ id: 3, name: "Design" }];
    mockLoadSkill.mockResolvedValue(
      customFixture({
        user_permission: "OWNER",
        public_permission: null,
        installation_policy: null,
        default_installation_policy: "AVAILABLE",
        group_shares: [
          { group_id: 3, group_name: "Design", permission: "VIEWER" },
        ],
        group_summaries: [
          {
            group_id: 3,
            group_name: "Design",
            permission: "VIEWER",
            installation_policy: "DEFAULT",
          },
        ],
      })
    );
    render(
      <ShareSkillModal
        mode="edit"
        skillId="custom-1"
        fallbackTitle="custom-1"
        open
        onClose={jest.fn()}
        onSaved={jest.fn()}
      />
    );
    await user.click(
      await screen.findByRole("button", { name: "Update access for Design" })
    );
    fireEvent.click(
      await screen.findByRole("option", { name: "Remove Access" })
    );

    expect(screen.getByText("Group setting only")).toBeInTheDocument();
    await user.click(
      screen.getByRole("button", { name: "Setting for Design" })
    );
    expect(
      await screen.findByRole("option", { name: "Remove Design" })
    ).toBeInTheDocument();
  });

  it("drops a shared group with no setting when the dialog removes its share", async () => {
    const user = setupUser();
    mockGroups = [{ id: 3, name: "Design" }];
    mockLoadSkill.mockResolvedValue(
      customFixture({
        user_permission: "OWNER",
        public_permission: null,
        group_shares: [
          { group_id: 3, group_name: "Design", permission: "VIEWER" },
        ],
        group_summaries: [
          {
            group_id: 3,
            group_name: "Design",
            permission: "VIEWER",
            installation_policy: null,
          },
        ],
      })
    );
    render(
      <ShareSkillModal
        mode="edit"
        skillId="custom-1"
        fallbackTitle="custom-1"
        open
        onClose={jest.fn()}
        onSaved={jest.fn()}
      />
    );
    await user.click(
      await screen.findByRole("button", { name: "Update access for Design" })
    );
    fireEvent.click(
      await screen.findByRole("option", { name: "Remove Access" })
    );

    expect(
      screen.queryByRole("button", { name: "Setting for Design" })
    ).not.toBeInTheDocument();
  });

  it("hides group settings from a member without manage:plugins", async () => {
    mockIsAdmin = false;
    mockLoadSkill.mockResolvedValue(
      customFixture({
        user_permission: "OWNER",
        public_permission: null,
        group_summaries: [
          {
            group_id: 3,
            group_name: "Design",
            permission: "VIEWER",
            installation_policy: null,
          },
        ],
      })
    );
    render(
      <ShareSkillModal
        mode="edit"
        skillId="custom-1"
        fallbackTitle="custom-1"
        open
        onClose={jest.fn()}
        onSaved={jest.fn()}
      />
    );
    await screen.findByLabelText("Change sharing scope");
    expect(screen.queryByText("Group Access")).not.toBeInTheDocument();
  });

  it("disables adding people for a member while Sharing is off", async () => {
    mockIsAdmin = false;
    mockSharing = false;
    mockLoadSkill.mockResolvedValue(
      customFixture({ user_permission: "OWNER", public_permission: null })
    );
    render(
      <ShareSkillModal
        mode="edit"
        skillId="custom-1"
        fallbackTitle="custom-1"
        open
        onClose={jest.fn()}
        onSaved={jest.fn()}
      />
    );
    expect(await screen.findByText("Sharing is turned off")).toBeVisible();
    expect(
      screen.getByPlaceholderText("Add users, groups, and accounts")
    ).toBeDisabled();
  });

  it.each([true, false])(
    "lets a member change share levels only while Sharing is on (on: %s)",
    async (sharingOn) => {
      mockIsAdmin = false;
      mockSharing = sharingOn;
      mockLoadSkill.mockResolvedValue(
        customFixture({
          user_permission: "OWNER",
          public_permission: null,
          user_shares: [
            {
              user: { id: "invitee", email: "invitee@example.com" },
              permission: "VIEWER",
            },
          ],
        })
      );
      const user = setupUser();
      render(
        <ShareSkillModal
          mode="edit"
          skillId="custom-1"
          fallbackTitle="custom-1"
          open
          onClose={jest.fn()}
          onSaved={jest.fn()}
        />
      );
      await screen.findByText("invitee@example.com");
      await user.click(
        screen.getByRole("button", {
          name: "Update access for invitee@example.com",
        })
      );
      expect(
        await screen.findByRole("option", { name: "Remove Access" })
      ).toBeVisible();
      expect(screen.queryByRole("option", { name: "Can edit" }) !== null).toBe(
        sharingOn
      );
    }
  );
});
