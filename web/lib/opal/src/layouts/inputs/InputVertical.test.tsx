import { render, screen } from "@tests/setup/test-utils";
import { InputVertical } from "@opal/layouts";

test("a muted title is small and muted; the default title is the field label", () => {
  const { rerender } = render(
    <InputVertical title="Base URL">
      <input aria-label="Base URL" />
    </InputVertical>
  );
  expect(screen.getByText("Base URL")).toHaveClass("font-main-ui-action");
  rerender(
    <InputVertical title="Base URL" mutedTitle>
      <input aria-label="Base URL" />
    </InputVertical>
  );
  const title = screen.getByText("Base URL");
  expect(title).toHaveClass("font-secondary-body");
  expect(
    title.closest('[style*="--content-title-color: var(--text-03)"]')
  ).not.toBeNull();
});
