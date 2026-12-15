import { render, screen, setupUser, waitFor } from "@tests/setup/test-utils";
import { toast } from "@opal/layouts";
import { FetchError } from "@/lib/fetcher";
import InviteUsersModal from "@/views/admin/UsersPage/InviteUsersModal";
import { inviteUsers } from "@/views/admin/UsersPage/svc";
import messages from "@/i18n/messages/en.json";

jest.mock("@/views/admin/UsersPage/svc", () => ({
  ...jest.requireActual("@/views/admin/UsersPage/svc"),
  inviteUsers: jest.fn(),
}));

const mockShowRefusal = jest.fn<boolean, [unknown]>();
jest.mock("@/lib/playground-sales/hooks", () => ({
  usePlaygroundRefusalToast: () => mockShowRefusal,
}));

const copy = messages.admin.users.inviteModal;

async function invite(email: string) {
  const user = setupUser();
  render(<InviteUsersModal open onOpenChange={jest.fn()} />);
  await user.type(
    screen.getByPlaceholderText(copy.emails.placeholder),
    `${email} `
  );
  await user.click(
    screen.getByRole("button", { name: copy.submitButton.label })
  );
}

afterEach(() => {
  jest.restoreAllMocks();
  mockShowRefusal.mockReset();
});

describe("InviteUsersModal refusals", () => {
  it("a playground refusal goes to the shared refusal toast", async () => {
    const refusal = new FetchError("Failed to invite users", 429, {
      error_code: "RATE_LIMITED",
      policy: "playground",
      limit_type: "users",
      detail: "Team is full.",
    });
    jest.mocked(inviteUsers).mockRejectedValue(refusal);
    mockShowRefusal.mockReturnValue(true);
    const errorToast = jest.spyOn(toast, "error").mockReturnValue("toast-id");

    await invite("new@example.com");

    await waitFor(() => expect(mockShowRefusal).toHaveBeenCalledWith(refusal));
    expect(errorToast).not.toHaveBeenCalled();
  });

  it("another failure shows its own message", async () => {
    jest.mocked(inviteUsers).mockRejectedValue(
      new FetchError("Failed to invite users", 500, {
        detail: "Server error.",
      })
    );
    mockShowRefusal.mockReturnValue(false);
    const errorToast = jest.spyOn(toast, "error").mockReturnValue("toast-id");

    await invite("new@example.com");

    await waitFor(() => expect(errorToast).toHaveBeenCalled());
    expect(errorToast.mock.calls[0]![0]).toBe("Server error.");
  });
});
