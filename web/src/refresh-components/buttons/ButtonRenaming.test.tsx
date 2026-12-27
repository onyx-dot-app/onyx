import { render, screen } from "@tests/setup/test-utils";
import ButtonRenaming from "@/refresh-components/buttons/ButtonRenaming";

test("the rename field uses the row title's font, with no box around it", () => {
  render(
    <ButtonRenaming
      initialName="Quarterly plan"
      onRename={jest.fn()}
      onClose={jest.fn()}
    />
  );
  const field = screen.getByRole("textbox");
  expect(field).toHaveClass("font-main-ui-body", "outline-none");
  expect(field).not.toHaveClass("font-main-content-body");
  expect(field).not.toHaveClass("outline");
  expect(field).not.toHaveClass("rounded-08");
});

test("the rename field opens with the whole name selected", () => {
  render(
    <ButtonRenaming
      initialName="Quarterly plan"
      onRename={jest.fn()}
      onClose={jest.fn()}
    />
  );
  const field = screen.getByRole<HTMLInputElement>("textbox");
  expect(field).toHaveFocus();
  expect(field.selectionStart).toBe(0);
  expect(field.selectionEnd).toBe("Quarterly plan".length);
});
