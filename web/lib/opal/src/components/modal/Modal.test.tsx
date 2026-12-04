import { render, screen } from "@tests/setup/test-utils";
import "@testing-library/jest-dom";
import userEvent from "@testing-library/user-event";
import { Button, InputSingleSelect, Modal, Popover } from "@opal/components";

Element.prototype.scrollIntoView = jest.fn();

function ScopeSelect() {
  return (
    <InputSingleSelect
      placeholder="Scope"
      value="personal"
      options={[
        { value: "personal", title: "Personal" },
        { value: "company", title: "Company" },
      ]}
    />
  );
}

/** Opens the select and holds the mouse down on "Company". */
async function pressCompany(): Promise<HTMLInputElement> {
  // jsdom has no stylesheet to lift Radix's `pointer-events: none` on the
  // body off the list.
  const user = userEvent.setup({ delay: null, pointerEventsCheck: 0 });
  const trigger = screen.getByRole<HTMLInputElement>("combobox", {
    name: "Scope",
  });
  await user.click(trigger);
  await user.pointer({
    keys: "[MouseLeft>]",
    target: screen.getByRole("option", { name: "Company" }),
  });
  return trigger;
}

describe("Modal", () => {
  it("keeps a select's label unselected while a row is pressed", async () => {
    render(
      <Modal open>
        <Modal.Content width="sm">
          <Modal.Header title="Scope" />
          <Modal.Body>
            <ScopeSelect />
          </Modal.Body>
        </Modal.Content>
      </Modal>
    );
    const trigger = await pressCompany();

    expect(screen.getByRole("dialog")).toContainElement(
      screen.getByRole("listbox")
    );
    expect(trigger.selectionStart).toBe(trigger.selectionEnd);
  });

  it("portals a select inside a popover above the popover", async () => {
    render(
      <Modal open>
        <Modal.Content width="sm">
          <Modal.Header title="Scope" />
          <Modal.Body>
            <Popover open>
              <Popover.Trigger asChild>
                <Button>Options</Button>
              </Popover.Trigger>
              <Popover.Content>
                <ScopeSelect />
              </Popover.Content>
            </Popover>
          </Modal.Body>
        </Modal.Content>
      </Modal>
    );
    const trigger = await pressCompany();

    expect(screen.getByRole("dialog", { name: "Scope" })).not.toContainElement(
      screen.getByRole("listbox")
    );
    expect(trigger.selectionStart).toBe(trigger.selectionEnd);
  });
});
