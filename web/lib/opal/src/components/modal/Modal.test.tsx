import { render, screen } from "@tests/setup/test-utils";
import "@testing-library/jest-dom";
import userEvent from "@testing-library/user-event";
import { InputSingleSelect, Modal } from "@opal/components";

Element.prototype.scrollIntoView = jest.fn();

describe("Modal", () => {
  it("keeps a select's label unselected while a row is pressed", async () => {
    // jsdom has no stylesheet to lift Radix's `pointer-events: none` on the
    // body off the list.
    const user = userEvent.setup({ delay: null, pointerEventsCheck: 0 });
    render(
      <Modal open>
        <Modal.Content width="sm">
          <Modal.Header title="Scope" />
          <Modal.Body>
            <InputSingleSelect
              placeholder="Scope"
              value="personal"
              options={[
                { value: "personal", title: "Personal" },
                { value: "company", title: "Company" },
              ]}
            />
          </Modal.Body>
        </Modal.Content>
      </Modal>
    );
    const trigger = screen.getByRole<HTMLInputElement>("combobox", {
      name: "Scope",
    });
    await user.click(trigger);
    await user.pointer({
      keys: "[MouseLeft>]",
      target: screen.getByRole("option", { name: "Company" }),
    });

    expect(screen.getByRole("dialog")).toContainElement(
      screen.getByRole("listbox")
    );
    expect(trigger.selectionStart).toBe(trigger.selectionEnd);
  });
});
