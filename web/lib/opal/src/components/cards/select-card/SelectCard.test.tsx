import { act, render, screen, setupUser } from "@tests/setup/test-utils";
import { SelectCard } from "@opal/components";

describe("SelectCard keyboard", () => {
  it("a roving card out of the tab order still opens on Enter once focused", async () => {
    const onClick = jest.fn();
    render(
      <SelectCard
        role="button"
        aria-label="Page 2"
        tabIndex={-1}
        onClick={onClick}
      >
        <p>Page 2</p>
      </SelectCard>
    );

    const card = screen.getByRole("button", { name: "Page 2" });
    act(() => card.focus());
    await setupUser().keyboard("{Enter}");

    expect(onClick).toHaveBeenCalledTimes(1);
  });

  it("a pointer-only card has no tab stop and no key handling, but answers clicks", async () => {
    const onClick = jest.fn();
    const user = setupUser();
    render(
      <SelectCard pointerOnly onClick={onClick}>
        <a href="#item">Item</a>
      </SelectCard>
    );

    const card = screen.getByText("Item").closest(".opal-select-card");
    expect(card).not.toHaveAttribute("tabindex");
    await user.tab();
    expect(screen.getByRole("link", { name: "Item" })).toHaveFocus();

    await user.click(card as HTMLElement);
    expect(onClick).toHaveBeenCalledTimes(1);
  });
});
