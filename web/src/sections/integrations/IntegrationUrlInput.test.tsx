import { fireEvent, render, screen, setupUser } from "@tests/setup/test-utils";
import IntegrationUrlInput, {
  type IntegrationUrlState,
} from "@/sections/integrations/IntegrationUrlInput";
import messages from "@/i18n/messages/en.json";

const add = messages.admin.integrations.add;
const LABEL = "Server URL";

function renderInput(
  state: IntegrationUrlState,
  extra: { disabled?: boolean; error?: string } = {}
) {
  const onChange = jest.fn();
  const onEdit = jest.fn();
  const onCheck = jest.fn();
  const onCancel = jest.fn();
  render(
    <IntegrationUrlInput
      label={LABEL}
      value="https://mcp.example.com"
      onChange={onChange}
      state={state}
      onEdit={onEdit}
      onCheck={onCheck}
      onCancel={onCancel}
      {...extra}
    />
  );
  return {
    user: setupUser(),
    onChange,
    onEdit,
    onCheck,
    onCancel,
    input: screen.getByRole("textbox", { name: LABEL }),
  };
}

test("a checked URL is read-only, and its pencil makes it editable", async () => {
  const { user, input, onEdit, onCheck } = renderInput("checked");
  expect(input).toHaveAttribute("readonly");
  expect(screen.queryByRole("button", { name: add.checkAgain })).toBeNull();

  await user.click(screen.getByRole("button", { name: add.editUrl }));
  expect(onEdit).toHaveBeenCalledTimes(1);
  // Enter checks only a URL that the user can edit.
  await user.type(input, "{Enter}");
  expect(onCheck).not.toHaveBeenCalled();
});

test("a changed URL has the refresh icon, which checks it", async () => {
  const { user, input, onCheck } = renderInput("changed");
  expect(input).not.toHaveAttribute("readonly");
  expect(screen.queryByRole("button", { name: add.editUrl })).toBeNull();

  await user.click(screen.getByRole("button", { name: add.checkAgain }));
  expect(onCheck).toHaveBeenCalledTimes(1);
});

test("Enter checks the URL while the user edits it", async () => {
  for (const state of ["editing", "changed"] as const) {
    const { user, input, onCheck, onChange } = renderInput(state);
    await user.type(input, "/{Enter}");
    expect(onChange).toHaveBeenCalledWith("https://mcp.example.com/");
    expect(onCheck).toHaveBeenCalledTimes(1);
    document.body.innerHTML = "";
  }
});

test("Enter that picks an IME candidate does not check the URL", () => {
  const { input, onCheck } = renderInput("editing");
  fireEvent.keyDown(input, { key: "Enter", isComposing: true });
  expect(onCheck).not.toHaveBeenCalled();
});

test("an editing URL has no icon", () => {
  renderInput("editing");
  expect(screen.queryByRole("button")).toBeNull();
});

test("a URL that Onyx checks shows a spinner and cannot change", async () => {
  const { user, input, onCheck, onCancel } = renderInput("checking");
  expect(screen.getByRole("status", { name: add.detecting })).toBeVisible();
  // Read-only, not disabled, so focus stays in the field.
  expect(input).toHaveAttribute("readonly");
  expect(input).toBeEnabled();
  expect(screen.queryByRole("button")).toBeNull();
  await user.type(input, "{Enter}{Escape}");
  expect(onCheck).not.toHaveBeenCalled();
  expect(onCancel).not.toHaveBeenCalled();
});

test("a click on a checked URL edits it", async () => {
  const { user, input, onEdit } = renderInput("checked");
  await user.click(input);
  expect(onEdit).toHaveBeenCalledTimes(1);
});

test("Escape cancels the edit", async () => {
  const { user, input, onCancel } = renderInput("changed");
  await user.type(input, "{Escape}");
  expect(onCancel).toHaveBeenCalledTimes(1);
});

test("a disabled URL turns its icons off, and the error shows under it", () => {
  renderInput("checked", { disabled: true, error: "Onyx cannot reach it." });
  expect(screen.getByRole("button", { name: add.editUrl })).toBeDisabled();
  expect(screen.getByText("Onyx cannot reach it.")).toBeVisible();
});
