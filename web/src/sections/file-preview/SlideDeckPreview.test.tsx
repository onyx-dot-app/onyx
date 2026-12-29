import { fireEvent, render, screen } from "@tests/setup/test-utils";
import { EMU_PER_PX, type PptxDeck } from "@/lib/filePreview/slides";
import SlideDeckPreview from "@/sections/file-preview/SlideDeckPreview";

const DECK: PptxDeck = {
  width_emu: 960 * EMU_PER_PX,
  height_emu: 540 * EMU_PER_PX,
  accents: [],
  slides: [1, 2, 3].map((number) => ({
    number,
    background: null,
    elements: [
      {
        kind: "line",
        x: 0,
        y: 0,
        w: 100 * EMU_PER_PX,
        h: 0,
        rotation: 0,
        color: null,
        width_emu: EMU_PER_PX,
        flip_h: false,
        flip_v: false,
      },
    ],
  })),
};

beforeAll(() => {
  Element.prototype.scrollIntoView = jest.fn();
});

test("the keys page the slides, but not from a control outside them", () => {
  render(
    <>
      <button type="button">Versions</button>
      <SlideDeckPreview deck={DECK} fileId="blob-1" />
    </>
  );
  const counter = screen.getByTestId("library-slide-counter");
  expect(counter).toHaveTextContent("1");

  fireEvent.keyDown(screen.getByRole("button", { name: "Versions" }), {
    key: "PageDown",
  });
  expect(counter).toHaveTextContent(/^1/);

  fireEvent.keyDown(document.body, { key: "PageDown" });
  expect(counter).toHaveTextContent(/^2/);
  fireEvent.keyDown(screen.getAllByTestId("library-slide-thumb")[0]!, {
    key: "End",
  });
  expect(counter).toHaveTextContent(/^3/);
});

test("a horizontal connector has a height, so it paints", () => {
  render(<SlideDeckPreview deck={DECK} fileId="blob-1" />);
  const line = screen
    .getAllByTestId("library-slide-thumb")[0]!
    .querySelector("svg");
  expect(line).toHaveStyle({ width: "100px", height: "1px" });
});
