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
  it("is a centred card by default", () => {
    render(
      <Modal open>
        <Modal.Content width="sm">
          <Modal.Header title="Centred" />
        </Modal.Content>
      </Modal>
    );
    expect(screen.getByRole("dialog")).toHaveAttribute(
      "data-placement",
      "center"
    );
  });

  it("is a side panel at the end edge with the end placement", () => {
    render(
      <Modal open>
        <Modal.Content placement="end">
          <Modal.Header title="Side" />
        </Modal.Content>
      </Modal>
    );
    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveAttribute("data-placement", "end");
    // A side panel is never centred on the page.
    expect(dialog).not.toHaveAttribute("data-viewport-centered");
    expect(dialog.style.left).toBe("");
  });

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
