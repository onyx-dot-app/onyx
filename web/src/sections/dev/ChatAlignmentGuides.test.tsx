import { render, screen, setupUser } from "@tests/setup/test-utils";
import { ChatAlignmentGuides } from "./ChatAlignmentGuides";

const storageKey = "onyx.chatAlignmentGuides";

beforeEach(() => localStorage.removeItem(storageKey));

it("toggles and persists individual groups without enabling the other groups", async () => {
  const user = setupUser();
  const slot = document.createElement("div");
  document.body.append(slot);
  const guide = render(<ChatAlignmentGuides slot={slot} />);
  const configure = () =>
    screen.getByRole("button", { name: "Configure visual guides" });
  const master = () => screen.getByRole("switch", { name: "Visual guides" });
  const edge = () => screen.getByRole("switch", { name: "Edge rails" });
  const content = () => screen.getByRole("switch", { name: "Content rails" });

  expect(master()).not.toBeChecked();
  expect(
    screen.queryByRole("switch", { name: "Edge rails" })
  ).not.toBeInTheDocument();
  expect(screen.queryByTestId("chat-alignment-guides")).not.toBeInTheDocument();
  await user.click(configure());
  expect(edge()).toBeChecked();
  expect(content()).toBeChecked();
  expect(
    screen.getByRole("switch", { name: "Text lines & padding" })
  ).toBeChecked();
  expect(screen.getByRole("switch", { name: "Icon boxes" })).toBeChecked();
  expect(
    screen.queryByRole("switch", { name: "Header rule" })
  ).not.toBeInTheDocument();
  expect(screen.getByRole("switch", { name: "Radius" })).not.toBeChecked();
  expect(screen.getByRole("switch", { name: "Spacing" })).not.toBeChecked();
  await user.click(content());
  await user.click(master());
  expect(screen.getByTestId("chat-alignment-guides")).toBeInTheDocument();
  await user.click(configure());
  expect(edge()).toBeChecked();
  expect(content()).not.toBeChecked();
  await user.click(master());
  expect(screen.queryByTestId("chat-alignment-guides")).not.toBeInTheDocument();
  guide.unmount();
  render(<ChatAlignmentGuides slot={slot} />);
  expect(master()).not.toBeChecked();
  await user.click(configure());
  expect(edge()).toBeChecked();
  expect(content()).not.toBeChecked();
  slot.remove();
});

it("turns all layers on and off from the panel or keyboard", async () => {
  const user = setupUser();
  const slot = document.createElement("div");
  document.body.append(slot);
  render(<ChatAlignmentGuides slot={slot} />);
  await user.click(
    screen.getByRole("button", { name: "Configure visual guides" })
  );
  await user.click(screen.getByRole("button", { name: "Turn all on" }));
  expect(screen.getAllByRole("switch", { checked: true })).toHaveLength(7);
  await user.keyboard("{Alt>}{Shift>}[KeyG]{/Shift}{/Alt}");
  expect(
    screen.getByRole("switch", { name: "Visual guides" })
  ).not.toBeChecked();
  expect(screen.queryByTestId("chat-alignment-guides")).not.toBeInTheDocument();
  slot.remove();
});

it("mounts the submenu in the Dev mode panel and dismisses it without closing Dev mode", async () => {
  const user = setupUser();
  const panel = document.createElement("div");
  const slot = document.createElement("div");
  panel.append(slot);
  document.body.append(panel);
  render(<ChatAlignmentGuides slot={slot} panel={panel} />);
  const trigger = screen.getByRole("button", {
    name: "Configure visual guides",
  });
  const submenu = () => screen.queryByRole("region", { name: "Visual guides" });
  await user.click(trigger);
  expect(submenu()?.parentElement).toBe(panel);
  expect(submenu()).toHaveFocus();
  await user.keyboard("{Escape}");
  expect(submenu()).not.toBeInTheDocument();
  expect(trigger).toHaveFocus();
  await user.click(trigger);
  await user.click(trigger);
  expect(submenu()).not.toBeInTheDocument();
  await user.click(trigger);
  await user.click(document.body);
  expect(submenu()).not.toBeInTheDocument();
  expect(trigger).toBeInTheDocument();
  panel.remove();
});

it("uses the transcript width for Edge rails and restores old header selections", () => {
  localStorage.setItem(storageKey, '["header"]');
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

it("measures a streamed answer before completion and keeps quoted and list text off the content rail", () => {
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
        <div data-chat-answer>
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

it.each([0, 500])(
  "uses the fallback textbox only when its width (%d) is positive",
  (width) => {
    localStorage.setItem(storageKey, '["content"]');
    const textboxRect = jest
      .spyOn(Element.prototype, "getBoundingClientRect")
      .mockImplementation(function (this: Element) {
        return DOMRect.fromRect({
          x: width > 0 && this.id === "onyx-chat-input-textbox" ? 180 : 0,
          width: this.id === "onyx-chat-input-textbox" ? width : 0,
        });
      });
    try {
      render(
        <>
          <div id="onyx-chat-input-textbox" />
          <ChatAlignmentGuides slot={null} />
        </>
      );
      expect(screen.queryByText("Content rail 0")).not.toBeInTheDocument();
      if (width > 0) {
        expect(screen.getByText("Content rail 180")).toBeInTheDocument();
        expect(screen.getByText("Content rail 680")).toBeInTheDocument();
      }
    } finally {
      textboxRect.mockRestore();
    }
  }
);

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

it("places radius labels outside the left and right edges of a surface", () => {
  localStorage.setItem(storageKey, '["radius"]');
  const rect = jest
    .spyOn(Element.prototype, "getBoundingClientRect")
    .mockImplementation(() =>
      DOMRect.fromRect({ x: 100, y: 100, width: 200, height: 80 })
    );
  const visibility = Element.prototype.checkVisibility;
  const elementsFromPoint = document.elementsFromPoint;
  Element.prototype.checkVisibility = () => true;
  document.elementsFromPoint = () => [document.body];
  try {
    render(
      <>
        <div
          data-testid="human-message-bubble"
          style={{
            borderTopLeftRadius: 16,
            borderTopRightRadius: 16,
          }}
        />
        <ChatAlignmentGuides slot={null} />
      </>
    );
    const [left, right] = screen.getAllByText("R16");
    expect(left?.parentElement).toHaveStyle({
      left: "-4px",
      transform: "translate(-100%, -50%)",
    });
    expect(right?.parentElement).toHaveStyle({
      left: "4px",
      transform: "translate(0, -50%)",
    });
  } finally {
    rect.mockRestore();
    Element.prototype.checkVisibility = visibility;
    document.elementsFromPoint = elementsFromPoint;
  }
});
