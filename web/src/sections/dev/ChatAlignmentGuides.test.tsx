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

it("uses the transcript width when the composer has no width", () => {
  localStorage.setItem(storageKey, '["edge"]');
  const columnRect = jest
    .spyOn(Element.prototype, "getBoundingClientRect")
    .mockImplementation(function (this: Element) {
      return this.hasAttribute("data-chat-transcript-column")
        ? DOMRect.fromRect({ x: 180, width: 600 })
        : DOMRect.fromRect({});
    });
  try {
    render(
      <>
        <div data-testid="app-composer-row">
          <div />
        </div>
        <div data-chat-transcript-column />
        <ChatAlignmentGuides slot={null} />
      </>
    );
    expect(screen.getByText("Card rail 180")).toBeInTheDocument();
    expect(screen.getByText("Card rail 780")).toBeInTheDocument();
  } finally {
    columnRect.mockRestore();
  }
});

it("keeps quoted and list text off the content rail", () => {
  localStorage.setItem(storageKey, '["content","indent"]');
  const createRange = document.createRange.bind(document);
  const ranges = jest.spyOn(document, "createRange").mockImplementation(() => {
    const range = createRange();
    range.getClientRects = () => {
      const x = Number(range.startContainer.parentElement?.dataset.x);
      const rect = DOMRect.fromRect({ x });
      return Object.assign([rect], { item: () => rect });
    };
    return range;
  });
  try {
    render(
      <>
        <div data-testid="onyx-ai-message">
          <div className="response-text">
            <blockquote>
              <p data-x="204">Quote</p>
            </blockquote>
            <ul>
              <li>
                <p data-x="214">List</p>
              </li>
            </ul>
            <p data-x="182">Answer</p>
          </div>
        </div>
        <ChatAlignmentGuides slot={null} />
      </>
    );
    expect(screen.getByText("Content rail 180")).toBeInTheDocument();
    expect(screen.getByText("Indent 1 202")).toBeInTheDocument();
    expect(screen.getByText("Indent 1 212")).toBeInTheDocument();
  } finally {
    ranges.mockRestore();
  }
});

it("measures padding on step title wrappers and list items", () => {
  localStorage.setItem(storageKey, '["textPadding"]');
  const createRange = document.createRange.bind(document);
  const style = window.getComputedStyle.bind(window);
  const ranges = jest.spyOn(document, "createRange").mockImplementation(() => {
    const range = createRange();
    range.getClientRects = () => {
      const x = Number(range.startContainer.parentElement?.dataset.x);
      if (!x) return Object.assign([], { item: () => null });
      const rect = DOMRect.fromRect({ x, y: 30, width: 100, height: 20 });
      return Object.assign([rect], { item: () => rect });
    };
    return range;
  });
  const styles = jest
    .spyOn(window, "getComputedStyle")
    .mockImplementation((element, pseudo) => {
      const computed = style(element);
      computed.overflowX = "visible";
      computed.overflowY = "visible";
      if (pseudo) computed.content = "none";
      return computed;
    });
  const visibility = Element.prototype.checkVisibility;
  const elementsFromPoint = document.elementsFromPoint;
  Element.prototype.checkVisibility = () => true;
  document.elementsFromPoint = () => [document.body];
  try {
    render(
      <>
        <div
          className="opal-line-card-title-text"
          style={{ paddingInlineStart: 2 }}
        >
          <p data-x="182">Step title</p>
        </div>
        <ul>
          <li style={{ paddingInlineStart: 2 }}>
            <p data-x="202">List item</p>
          </li>
        </ul>
        <ChatAlignmentGuides slot={null} />
      </>
    );
    const overlay = screen.getByTestId("chat-alignment-guides");
    expect(Array.from(overlay.querySelectorAll("[data-text-pad]"))).toEqual([
      expect.objectContaining({
        style: expect.objectContaining({ left: "180px", width: "2px" }),
      }),
      expect.objectContaining({
        style: expect.objectContaining({ left: "200px", width: "2px" }),
      }),
    ]);
  } finally {
    ranges.mockRestore();
    styles.mockRestore();
    Element.prototype.checkVisibility = visibility;
    document.elementsFromPoint = elementsFromPoint;
  }
});
