/**
 * @jest-environment jsdom
 */
import { render, screen, setupUser, waitFor } from "@tests/setup/test-utils";
import Verify from "@/app/auth/verify-email/Verify";

const mockLoad = jest.fn();

jest.mock("@opal/navigation", () => ({
  ...jest.requireActual("@opal/navigation"),
  useSearchParams: () => new URLSearchParams("token=emailed-token"),
  useNavigation: () => ({ load: mockLoad }),
}));

let fetchSpy: jest.SpyInstance;

beforeEach(() => {
  mockLoad.mockClear();
  fetchSpy = jest.spyOn(global, "fetch");
});

afterEach(() => {
  fetchSpy.mockRestore();
});

function verifyCalls() {
  return fetchSpy.mock.calls.filter(([url]) => url === "/api/auth/verify");
}

test("opening the link does not verify the account", () => {
  render(<Verify user={null} />);

  expect(screen.getByLabelText("Password")).toBeInTheDocument();
  expect(verifyCalls()).toHaveLength(0);
});

test("sends the password with the token", async () => {
  fetchSpy.mockResolvedValue({ ok: true, json: async () => ({}) });
  const user = setupUser();
  render(<Verify user={null} />);

  await user.type(screen.getByLabelText("Password"), "my-password");
  await user.click(screen.getByRole("button", { name: "Verify email" }));

  await waitFor(() =>
    expect(mockLoad).toHaveBeenCalledWith("/auth/login?verified=true")
  );
  expect(JSON.parse(verifyCalls()[0]?.[1].body)).toEqual({
    token: "emailed-token",
    password: "my-password",
  });
});

test("a wrong password can be corrected", async () => {
  fetchSpy.mockResolvedValue({
    ok: false,
    json: async () => ({ detail: "VERIFY_USER_WRONG_PASSWORD" }),
  });
  const user = setupUser();
  render(<Verify user={null} />);

  await user.type(screen.getByLabelText("Password"), "wrong");
  await user.click(screen.getByRole("button", { name: "Verify email" }));

  expect(
    await screen.findByText(/This password is not correct/)
  ).toBeInTheDocument();
  expect(mockLoad).not.toHaveBeenCalled();
  expect(screen.getByRole("button", { name: "Verify email" })).toBeEnabled();
});
