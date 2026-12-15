import { render, screen, setupUser } from "@tests/setup/test-utils";
import { AddPeoplePicker } from "@/sections/modals/AddPeoplePicker";

function open() {
  render(
    <AddPeoplePicker
      existingUserIds={new Set()}
      existingGroupIds={new Set()}
      users={[{ id: "u1", email: "ann@example.com" }]}
      groups={[{ id: 3, name: "Sales", is_default: false }]}
      stagedUsers={[]}
      stagedGroups={[]}
      onAddUser={jest.fn()}
      onAddGroup={jest.fn()}
      onRemoveUser={jest.fn()}
      onRemoveGroup={jest.fn()}
    />
  );
}

test("an empty field suggests the groups first, then the people", async () => {
  open();
  await setupUser().click(
    screen.getByPlaceholderText("Add users, groups, and accounts")
  );
  const options = await screen.findAllByRole("option");
  expect(options.map((option) => option.textContent)).toEqual([
    expect.stringContaining("Sales"),
    expect.stringContaining("ann@example.com"),
  ]);
});
