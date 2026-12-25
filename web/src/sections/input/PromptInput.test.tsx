import { useState } from "react";
import {
  act,
  fireEvent,
  render,
  screen,
  setupUser,
} from "@tests/setup/test-utils";
import type { PlacedMention } from "@/lib/chat/types";
import type { PickerSections } from "@/lib/skills/picker";
import PromptInput from "@/sections/input/PromptInput";

const SKILLS: PickerSections = {
  skills: [
    { name: "pptx", forEveryone: true },
    { name: "code-review", forEveryone: false },
  ].map(({ name, forEveryone }) => ({
    kind: "skill",
    name,
    path: "",
    description: "",
    forEveryone,
  })),
  integrations: [],
};
let mockSkills = SKILLS;
jest.mock("@/lib/skills/hooks", () => ({
  ...jest.requireActual<typeof import("@/lib/skills/hooks")>(
    "@/lib/skills/hooks"
  ),
  useChatSkills: () => ({
    entries: mockSkills,
    onInputFocus: () => undefined,
    loaded: true,
  }),
}));

let changes: { text: string; mentions: PlacedMention[] }[] = [];

function Field({
  initial,
  picks,
  savedPicks = [],
  shared,
}: {
  initial: string;
  /** Pass picks, as a form that saves them does. */
  picks?: boolean;
  savedPicks?: PlacedMention[];
  shared?: boolean;
}) {
  const [value, setValue] = useState(initial);
  const [mentions, setMentions] = useState<PlacedMention[]>(savedPicks);
  return (
    <PromptInput
      value={value}
      shared={shared}
      mentions={picks ? mentions : undefined}
      onChange={(text, next) => {
        changes.push({ text, mentions: next });
        setValue(text);
        setMentions(next);
      }}
      placeholder="Describe the task"
    />
  );
}

function skillTiles() {
  return Array.from(
    screen.getByRole("textbox").querySelectorAll('[data-mention-type="skill"]'),
    (tile) => tile.textContent
  );
}

// jsdom has no layout; the `/` menu anchors at the caret's rect.
const rangeRect = Range.prototype.getBoundingClientRect;
const rangeRects = Range.prototype.getClientRects;
beforeAll(() => {
  Range.prototype.getBoundingClientRect = () => new DOMRect();
  // SAFETY: the code reads only `[0]` of the list, which is absent here.
  Range.prototype.getClientRects = () => [] as unknown as DOMRectList;
});
afterAll(() => {
  Range.prototype.getBoundingClientRect = rangeRect;
  Range.prototype.getClientRects = rangeRects;
});

beforeEach(() => {
  changes = [];
  mockSkills = SKILLS;
});

it("shows the skills that saved instructions name as tiles", () => {
  render(<Field initial="Use /pptx, not /unknown or a/code-review." />);

  expect(skillTiles()).toEqual(["pptx"]);
  expect(screen.getByRole("textbox")).toHaveTextContent(
    "Use pptx, not /unknown or a/code-review."
  );
  expect(changes).toEqual([]);
});

it("puts a skill picked from the `/` menu in the text as `/name`", async () => {
  const user = setupUser();
  render(<Field initial="" picks />);

  await user.type(screen.getByRole("textbox"), "Make a deck with /pp");
  expect(await screen.findByTestId("skill-picker-popover")).toHaveTextContent(
    "/pptx"
  );
  await user.keyboard("{Enter}");

  expect(skillTiles()).toEqual(["pptx"]);
  expect(changes.at(-1)).toEqual({
    text: "Make a deck with /pptx ",
    mentions: [{ type: "skill", name: "pptx", index: 17 }],
  });
});

it("leaves the focus where it is when it mounts", () => {
  render(<Field initial="Use /pptx." />);

  expect(screen.getByRole("textbox")).not.toHaveFocus();
});

it("takes Enter as a newline, not the browser's paragraph `<div>`", async () => {
  const user = setupUser();
  render(<Field initial="" picks />);
  const input = screen.getByRole("textbox");
  await user.type(input, "First line");

  // A browser's Enter in a contentEditable asks for a paragraph.
  const enter = new InputEvent("beforeinput", {
    inputType: "insertParagraph",
    bubbles: true,
    cancelable: true,
  });
  act(() => {
    input.dispatchEvent(enter);
  });
  await user.type(input, "/pp");
  expect(await screen.findByTestId("skill-picker-popover")).toHaveTextContent(
    "/pptx"
  );
  await user.keyboard("{Enter}");

  expect(enter.defaultPrevented).toBe(true);
  expect(input.querySelector("div")).toBeNull();
  expect(changes.at(-1)?.text).toBe("First line\n/pptx ");
});

function tileWarnings() {
  return Object.fromEntries(
    Array.from(
      screen
        .getByRole("textbox")
        .querySelectorAll('[data-mention-type="skill"]'),
      (tile) => [
        tile.textContent,
        tile.classList.contains("bg-status-warning-01")
          ? tile.getAttribute("aria-description")
          : null,
      ]
    )
  );
}

it("warns on a skill that some users lack, in a shared prompt only", () => {
  const { unmount } = render(
    <Field initial="Use /pptx and /code-review." shared />
  );

  expect(tileWarnings()).toEqual({
    pptx: null,
    "code-review":
      "Some people do not have this skill. For them, this text does nothing.",
  });

  unmount();
  render(<Field initial="Use /pptx and /code-review." />);
  expect(tileWarnings()).toEqual({ pptx: null, "code-review": null });
});

it("warns on a saved pick of a skill that the user no longer has", () => {
  render(
    <Field
      initial="Use /gone and /pptx."
      picks
      savedPicks={[
        { type: "skill", name: "gone", index: 4 },
        { type: "skill", name: "pptx", index: 14 },
      ]}
    />
  );

  expect(tileWarnings()).toEqual({
    gone: "You do not have this skill. Remove it, or ask an admin for access.",
    pptx: null,
  });
});

it("reports a tile that identical plain text replaced", () => {
  render(
    <Field
      initial="Use /pptx now"
      picks
      savedPicks={[{ type: "skill", name: "pptx", index: 4 }]}
    />
  );
  const input = screen.getByRole("textbox");
  const tile = input.querySelector('[data-mention-type="skill"]');
  if (!tile) throw new Error("No tile");

  // A paste of the same text over the selected tile.
  tile.replaceWith(document.createTextNode("/pptx"));
  fireEvent.input(input);

  expect(changes.at(-1)).toEqual({ text: "Use /pptx now", mentions: [] });
});

it("shows a tile on each `/name` of a saved pick", () => {
  render(
    <Field
      initial="Compare /pptx with /pptx"
      picks
      savedPicks={[{ type: "skill", name: "pptx", index: 19 }]}
    />
  );

  expect(skillTiles()).toEqual(["pptx", "pptx"]);
});

it("pastes the plain text of a rich clipboard", async () => {
  const user = setupUser();
  render(<Field initial="" picks />);
  const input = screen.getByRole("textbox");
  await user.click(input);

  const paste = fireEvent.paste(input, {
    clipboardData: {
      getData: (type: string) =>
        type === "text/plain"
          ? "Team\tRegion"
          : "<table><tr><td>Team</td><td>Region</td></tr></table>",
    },
  });

  expect(paste).toBe(false);
  expect(changes.at(-1)?.text).toBe("Team\tRegion");
});

it("keeps the tile of a skill that the user no longer has", () => {
  const { rerender } = render(<Field initial="Use /code-review." />);
  expect(skillTiles()).toEqual(["code-review"]);

  mockSkills = { ...SKILLS, skills: SKILLS.skills.slice(0, 1) };
  rerender(<Field initial="Use /code-review." />);

  expect(skillTiles()).toEqual(["code-review"]);
  expect(
    screen
      .getByRole("textbox")
      .querySelector('[data-mention-type="skill"]')
      ?.getAttribute("aria-description")
  ).toBe("You do not have this skill. Remove it, or ask an admin for access.");
});
