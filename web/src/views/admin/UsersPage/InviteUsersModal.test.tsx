import { render, screen, setupUser, waitFor } from "@tests/setup/test-utils";
import { toast } from "@opal/layouts";
import { CONTACT_SALES_URL } from "@/lib/constants";
import { FetchError } from "@/lib/fetcher";
import InviteUsersModal from "@/views/admin/UsersPage/InviteUsersModal";
import { inviteUsers } from "@/views/admin/UsersPage/svc";
import messages from "@/i18n/messages/en.json";

jest.mock("@/views/admin/UsersPage/svc", () => ({
  ...jest.requireActual("@/views/admin/UsersPage/svc"),
  inviteUsers: jest.fn(),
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

afterEach(() => jest.restoreAllMocks());

describe("InviteUsersModal refusals", () => {
  it.each([
    [
      "the team's cap on people",
      {
        error_code: "RATE_LIMITED",
        limit_type: "users",
        detail: "Team is full.",
      },
    ],
    [
      "an address off the team's domain",
      { error_code: "PLAYGROUND_RESTRICTED", detail: "Not on example.com." },
    ],
  ])("a playground refusal of %s offers to talk to sales", async (_, body) => {
    jest
      .mocked(inviteUsers)
      .mockRejectedValue(new FetchError("Failed to invite users", 429, body));
    const errorToast = jest.spyOn(toast, "error").mockReturnValue("toast-id");
    const open = jest.spyOn(window, "open").mockReturnValue(null);

    await invite("new@example.com");

    await waitFor(() => expect(errorToast).toHaveBeenCalled());
    const [message, options] = errorToast.mock.calls[0]!;
    expect(message).toBe(body.detail);
    expect(options?.action?.label).toBe(copy.toasts.talkToSales);
    options?.action?.onClick();
    expect(open).toHaveBeenCalledWith(
      CONTACT_SALES_URL,
      "_blank",
      "noopener,noreferrer"
    );
  });

  it("another failure shows its message with no sales offer", async () => {
    jest.mocked(inviteUsers).mockRejectedValue(
      new FetchError("Failed to invite users", 500, {
        detail: "Server error.",
      })
    );
    const errorToast = jest.spyOn(toast, "error").mockReturnValue("toast-id");

    await invite("new@example.com");

    await waitFor(() => expect(errorToast).toHaveBeenCalled());
    const [message, options] = errorToast.mock.calls[0]!;
    expect(message).toBe("Server error.");
    expect(options?.action).toBeUndefined();
  });
});
