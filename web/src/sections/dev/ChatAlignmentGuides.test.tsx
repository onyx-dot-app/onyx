import { render, screen, setupUser } from "@tests/setup/test-utils";
import { ChatAlignmentGuides } from "./ChatAlignmentGuides";

const storageKey = "onyx.chatAlignmentGuides";

beforeEach(() => localStorage.removeItem(storageKey));

it("toggles and persists individual layers without enabling the other layers", async () => {
  const user = setupUser();
  const slot = document.createElement("div");
  document.body.append(slot);
  const guide = render(<ChatAlignmentGuides slot={slot} />);
  const card = () => screen.getByRole("button", { name: "Card rail" });
  const content = () => screen.getByRole("button", { name: "Content rail" });

  expect(card()).toHaveAttribute("aria-pressed", "false");
  expect(screen.queryByTestId("chat-alignment-guides")).not.toBeInTheDocument();
  await user.click(card());
  expect(card()).toHaveAttribute("aria-pressed", "true");
  expect(content()).toHaveAttribute("aria-pressed", "false");
  expect(screen.getByTestId("chat-alignment-guides")).toBeInTheDocument();
  expect(localStorage.getItem(storageKey)).toBe('["edge"]');
  guide.unmount();
  render(<ChatAlignmentGuides slot={slot} />);
  expect(card()).toHaveAttribute("aria-pressed", "true");
  expect(content()).toHaveAttribute("aria-pressed", "false");
  slot.remove();
});

it("turns all layers on and off from the panel or keyboard", async () => {
  const user = setupUser();
  const slot = document.createElement("div");
  document.body.append(slot);
  render(<ChatAlignmentGuides slot={slot} />);
  await user.click(screen.getByRole("button", { name: "Turn all on" }));
  expect(screen.getAllByRole("button", { pressed: true })).toHaveLength(9);
  await user.keyboard("{Alt>}{Shift>}[KeyG]{/Shift}{/Alt}");
  expect(screen.getAllByRole("button", { pressed: false })).toHaveLength(9);
  expect(screen.queryByTestId("chat-alignment-guides")).not.toBeInTheDocument();
  slot.remove();
});
