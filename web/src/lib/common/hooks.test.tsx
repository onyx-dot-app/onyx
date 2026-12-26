import { render, screen } from "@tests/setup/test-utils";
import { Text } from "@opal/components";
import { Permission } from "@/lib/types";
import { useNoModelsTooltip } from "@/lib/common/hooks";

let mockPermissions: Permission[] = [];
jest.mock("@/providers/UserProvider", () => ({
  useUser: () => ({ permissions: mockPermissions, adminCapabilities: [] }),
}));

function Tooltip() {
  return <Text as="p">{useNoModelsTooltip()("voice")}</Text>;
}

test("someone who manages the providers gets the link to AI Providers", () => {
  mockPermissions = [Permission.MANAGE_LLMS];
  render(<Tooltip />);

  expect(
    screen.getByText(/No voice models found\. Set one up in the/)
  ).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "AI Providers" })).toHaveAttribute(
    "href",
    "/admin/ai-providers"
  );
});

test("anyone else is told to ask their admin", () => {
  mockPermissions = [];
  render(<Tooltip />);

  expect(
    screen.getByText(
      "No voice models found. Ask your admin to set one up first."
    )
  ).toBeInTheDocument();
  expect(screen.queryByRole("link")).toBeNull();
});
