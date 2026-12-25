import React, { useLayoutEffect, useState } from "react";
import { act, render, screen } from "@tests/setup/test-utils";
import "@testing-library/jest-dom";
import userEvent from "@testing-library/user-event";
import { Button, Dropdown, InputTypeIn } from "@opal/components";
import { scrollWithinList } from "@opal/components/dropdown/list";
import { markdown } from "@opal/utils";
import type {
  DropdownItem,
  DropdownMenuItem,
  DropdownOption,
  DropdownView,
} from "@opal/components";

jest.mock("react-dom", () => ({
  ...jest.requireActual("react-dom"),
  createPortal: (node: React.ReactNode) => node,
}));

Element.prototype.scrollIntoView = jest.fn();

const ITEMS: DropdownItem[] = [
  { kind: "option", value: "apple", title: "Apple" },
  { kind: "option", value: "banana", title: "Banana", disabled: true },
  {
    kind: "group",
    title: "Citrus",
    foldable: true,
    items: [
      { kind: "option", value: "lemon", title: "Lemon" },
      { kind: "option", value: "lime", title: "Lime" },
    ],
  },
  {
    kind: "group",
    title: "Berries",
    items: [{ kind: "option", value: "strawberry", title: "Strawberry" }],
  },
];

interface HarnessProps {
  items?: DropdownItem[];
  onSelect?: (option: DropdownOption) => void;
  onCreate?: (text: string) => void;
}

/** A type-in trigger over the items; what a pick means is the test's. */
function Harness({ items = ITEMS, onSelect, onCreate }: HarnessProps) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [picked, setPicked] = useState("");
  return (
    <Dropdown open={open} onOpenChange={setOpen}>
      <Dropdown.Trigger asChild typeIn>
        <InputTypeIn
          placeholder="Fruit"
          aria-label="Fruit"
          value={query}
          onChange={(e) => {
            setQuery(e.target.value);
            setOpen(true);
          }}
        />
      </Dropdown.Trigger>
      <Dropdown.Data
        items={items}
        label="Fruit"
        query={query}
        value={picked}
        onSelect={(option) => {
          setPicked(option.value);
          onSelect?.(option);
        }}
        create={
          onCreate && query.trim() !== ""
            ? { text: query.trim(), onCreate }
            : undefined
        }
      />
    </Dropdown>
  );
}

interface MenuHarnessProps {
  onAction: jest.Mock;
  onToggle: jest.Mock;
  onSecondary?: jest.Mock;
}

/** A button trigger over a menu: an action, a toggle and a custom row. */
function MenuHarness({ onAction, onToggle, onSecondary }: MenuHarnessProps) {
  const [checked, setChecked] = useState(false);
  const items: DropdownMenuItem[] = [
    { kind: "action", id: "rename", title: "Rename", onSelect: onAction },
    {
      kind: "toggle",
      id: "pin",
      title: "Pinned",
      checked,
      onCheckedChange: (next) => {
        setChecked(next);
        onToggle(next);
      },
    },
    {
      kind: "custom",
      id: "custom",
      keywords: ["settings"],
      onSecondary,
      render: ({ highlighted, props }) => (
        <div data-highlighted={highlighted || undefined} {...props}>
          Settings
        </div>
      ),
    },
  ];
  return (
    <Dropdown>
      <Dropdown.Trigger asChild>
        <button type="button">Actions</button>
      </Dropdown.Trigger>
      <Dropdown.Data label="Actions" items={items} />
    </Dropdown>
  );
}

function setupUser() {
  return userEvent.setup({ delay: null });
}

function highlighted() {
  return screen
    .queryAllByRole("option")
    .filter((o) => o.getAttribute("data-interaction") === "hover")
    .map((o) => o.textContent);
}

describe("Dropdown picker", () => {
  test("the trigger carries the combobox wiring and ArrowDown opens the list", async () => {
    const user = setupUser();
    render(<Harness />);
    const trigger = screen.getByRole("combobox", { name: "Fruit" });
    expect(trigger).toHaveAttribute("aria-expanded", "false");
    expect(trigger).toHaveAttribute("aria-haspopup", "listbox");
    expect(trigger).toHaveAttribute("aria-autocomplete", "list");
    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();

    // Focus without a click: a click on a type-in opens it by itself.
    trigger.focus();
    await user.keyboard("{ArrowDown}");
    expect(trigger).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("listbox", { name: "Fruit" })).toBeInTheDocument();
    expect(highlighted()).toEqual(["Apple"]);
    expect(trigger).toHaveAttribute(
      "aria-activedescendant",
      screen.getByRole("option", { name: "Apple" }).id
    );
  });

  test("the walk skips a disabled row, stops on a folded title, and wraps", async () => {
    const user = setupUser();
    render(<Harness />);
    await user.click(screen.getByRole("combobox", { name: "Fruit" }));
    await user.keyboard("{ArrowDown}");
    expect(highlighted()).toEqual(["Apple"]);

    await user.keyboard("{ArrowDown}");
    expect(highlighted()).toEqual([]);
    expect(screen.getByRole("button", { name: /Citrus/ })).toHaveAttribute(
      "data-interaction",
      "hover"
    );
    expect(screen.queryByRole("option", { name: "Lemon" })).toBeNull();

    // Enter on the title unfolds it; its rows join the walk.
    await user.keyboard("{Enter}");
    expect(screen.getByRole("option", { name: "Lemon" })).toBeInTheDocument();
    await user.keyboard("{ArrowDown}");
    expect(highlighted()).toEqual(["Lemon"]);

    // Past the last row the walk wraps to the first.
    await user.keyboard("{ArrowDown}{ArrowDown}{ArrowDown}");
    expect(highlighted()).toEqual(["Apple"]);
  });

  test("Enter picks the highlighted row and closes; Escape closes", async () => {
    const user = setupUser();
    const onSelect = jest.fn();
    render(<Harness onSelect={onSelect} />);
    const trigger = screen.getByRole("combobox", { name: "Fruit" });
    await user.click(trigger);
    await user.keyboard("{ArrowDown}{Enter}");
    expect(onSelect).toHaveBeenCalledWith(
      expect.objectContaining({ value: "apple" })
    );
    expect(trigger).toHaveAttribute("aria-expanded", "false");

    await user.keyboard("{ArrowDown}");
    expect(trigger).toHaveAttribute("aria-expanded", "true");
    await user.keyboard("{Escape}");
    expect(trigger).toHaveAttribute("aria-expanded", "false");
  });

  test("an open list takes Escape before a dialog's document listener", async () => {
    const user = setupUser();
    render(<Harness />);
    // A dialog listens for Escape on the document in the capture phase.
    const dialogEscape = jest.fn();
    const onDocumentKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") dialogEscape();
    };
    document.addEventListener("keydown", onDocumentKeyDown, true);
    try {
      const trigger = screen.getByRole("combobox", { name: "Fruit" });
      await user.click(trigger);
      await user.keyboard("{ArrowDown}");
      expect(trigger).toHaveAttribute("aria-expanded", "true");
      await user.keyboard("{Escape}");
      expect(trigger).toHaveAttribute("aria-expanded", "false");
      expect(dialogEscape).not.toHaveBeenCalled();
      await user.keyboard("{Escape}");
      expect(dialogEscape).toHaveBeenCalledTimes(1);
    } finally {
      document.removeEventListener("keydown", onDocumentKeyDown, true);
    }
  });

  test("ArrowRight from a text field reaches a row's secondary control once the caret is at the end", async () => {
    const user = setupUser();
    const onSecondary = jest.fn();
    const items: DropdownItem[] = [
      {
        kind: "custom",
        id: "folder",
        pinned: true,
        onSecondary,
        render: ({ props }) => <div {...props}>Folder</div>,
      },
      ...ITEMS,
    ];
    render(<Harness items={items} />);
    const field = screen.getByRole("combobox", { name: "Fruit" });
    await user.click(field);
    // An empty field: the caret is at its end.
    await user.keyboard("{ArrowDown}{ArrowRight}");
    expect(onSecondary).toHaveBeenCalledTimes(1);

    await user.type(field, "ab");
    (field as HTMLInputElement).setSelectionRange(1, 1);
    await user.keyboard("{ArrowRight}");
    expect(onSecondary).toHaveBeenCalledTimes(1);
  });

  test("the query filters the rows and opens folded groups to show matches", async () => {
    const user = setupUser();
    render(<Harness />);
    await user.type(screen.getByRole("combobox", { name: "Fruit" }), "li");
    expect(screen.getByRole("option", { name: "Lime" })).toBeInTheDocument();
    expect(screen.queryByRole("option", { name: "Apple" })).toBeNull();
    expect(screen.queryByRole("option", { name: "Strawberry" })).toBeNull();
  });

  test("a highlight follows its row when the query filters the list", async () => {
    const user = setupUser();
    const onSelect = jest.fn();
    render(<Harness onSelect={onSelect} />);
    const trigger = screen.getByRole("combobox", { name: "Fruit" });
    await user.click(trigger);
    await user.keyboard("{ArrowDown}{ArrowDown}{Enter}{ArrowDown}{ArrowDown}");
    expect(highlighted()).toEqual(["Lime"]);

    // "li" keeps Lime and drops the rows before it; the highlight follows.
    await user.type(trigger, "li");
    expect(highlighted()).toEqual(["Lime"]);
    await user.keyboard("{Enter}");
    expect(onSelect).toHaveBeenCalledWith(
      expect.objectContaining({ value: "lime" })
    );
  });

  test("a highlight clears when its row filters out", async () => {
    const user = setupUser();
    render(<Harness />);
    const trigger = screen.getByRole("combobox", { name: "Fruit" });
    await user.click(trigger);
    await user.keyboard("{ArrowDown}");
    expect(highlighted()).toEqual(["Apple"]);

    await user.type(trigger, "straw");
    expect(highlighted()).toEqual([]);
    expect(trigger).not.toHaveAttribute("aria-activedescendant");
  });

  test("the create row is pinned first and Enter commits its text", async () => {
    const user = setupUser();
    const onCreate = jest.fn();
    render(<Harness onCreate={onCreate} />);
    await user.type(screen.getByRole("combobox", { name: "Fruit" }), "kiwi");
    const options = screen.getAllByRole("option");
    expect(options[0]).toHaveTextContent("kiwi");

    await user.keyboard("{ArrowDown}{Enter}");
    expect(onCreate).toHaveBeenCalledWith("kiwi");
  });

  test("Tab walks the rows from a type-in and keeps the list open", async () => {
    const user = setupUser();
    render(<Harness />);
    const trigger = screen.getByRole("combobox", { name: "Fruit" });
    await user.click(trigger);
    await user.keyboard("{ArrowDown}");
    expect(highlighted()).toEqual(["Apple"]);

    await user.keyboard("{Tab}");
    expect(highlighted()).not.toEqual(["Apple"]);
    expect(trigger).toHaveAttribute("aria-expanded", "true");
    expect(trigger).toHaveFocus();
  });

  test("a selected value reads as selected", async () => {
    const user = setupUser();
    render(<Harness />);
    const trigger = screen.getByRole("combobox", { name: "Fruit" });
    await user.click(trigger);
    await user.keyboard("{ArrowDown}{Enter}");
    await user.keyboard("{ArrowDown}");
    expect(screen.getByRole("option", { name: "Apple" })).toHaveAttribute(
      "aria-selected",
      "true"
    );
    expect(screen.getByRole("option", { name: "Strawberry" })).toHaveAttribute(
      "aria-selected",
      "false"
    );
  });

  test("a linked option's note shows its markdown link as text", async () => {
    const user = setupUser();
    render(
      <Harness
        items={[
          {
            kind: "option",
            value: "docs",
            title: "Docs",
            href: "/docs",
            info: markdown("See [the guide](/guide)"),
          },
        ]}
      />
    );
    await user.click(screen.getByRole("combobox", { name: "Fruit" }));
    const row = screen.getByRole("option", { name: /Docs/ });
    expect(row).toHaveTextContent("See the guide");
    expect(row.querySelector("a a")).toBeNull();
    expect(row.querySelector('a[href="/guide"]')).toBeNull();
  });
});

/** A button trigger over the grouped picker items, so the arrows reach the groups. */
function ButtonPickerHarness() {
  const [picked, setPicked] = useState("");
  return (
    <Dropdown>
      <Dropdown.Trigger asChild>
        <button type="button" aria-label="Fruit">
          Fruit
        </button>
      </Dropdown.Trigger>
      <Dropdown.Data
        items={ITEMS}
        label="Fruit"
        value={picked}
        onSelect={(option) => setPicked(option.value)}
      />
    </Dropdown>
  );
}

/** One list, two button triggers. */
function TwoTriggersHarness() {
  const [picked, setPicked] = useState("");
  return (
    <Dropdown>
      <Dropdown.Trigger asChild>
        <button type="button" aria-label="Left">
          Left
        </button>
      </Dropdown.Trigger>
      <Dropdown.Trigger asChild>
        <button type="button" aria-label="Right">
          Right
        </button>
      </Dropdown.Trigger>
      <Dropdown.Data
        items={ITEMS}
        label="Fruit"
        value={picked}
        onSelect={(option) => setPicked(option.value)}
      />
    </Dropdown>
  );
}

describe("Dropdown triggers", () => {
  test("a click on another trigger toggles the list rather than reopening it", async () => {
    const user = setupUser();
    render(<TwoTriggersHarness />);
    // A button that triggers a picker keeps its role, and so its name.
    const left = screen.getByRole("button", { name: "Left" });
    const right = screen.getByRole("button", { name: "Right" });
    await user.click(left);
    expect(left).toHaveAttribute("aria-expanded", "true");

    await user.click(right);
    expect(right).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("listbox")).toBeNull();

    await user.click(right);
    expect(right).toHaveAttribute("aria-expanded", "true");
  });
});

interface ReopenHarnessProps {
  /** The selected rows in the first commit of each open. */
  onOpenCommit: (selected: string[]) => void;
}

/** A picker that reads its rows in the commit that opens it. A parent's
 * layout effect runs after the list's own, but before the re-render that the
 * list's layout effect schedules. */
function ReopenHarness({ onOpenCommit }: ReopenHarnessProps) {
  const [open, setOpen] = useState(false);
  const [picked, setPicked] = useState("apple");
  useLayoutEffect(() => {
    if (!open) return;
    onOpenCommit(
      screen
        .queryAllByRole("option")
        .filter((option) => option.getAttribute("aria-selected") === "true")
        .map((option) => option.textContent ?? "")
    );
  }, [open, onOpenCommit]);
  return (
    <Dropdown open={open} onOpenChange={setOpen}>
      <Dropdown.Trigger asChild>
        <button type="button" aria-label="Fruit">
          Fruit
        </button>
      </Dropdown.Trigger>
      <Dropdown.Data
        items={[
          { kind: "option", value: "apple", title: "Apple" },
          { kind: "option", value: "pear", title: "Pear" },
        ]}
        label="Fruit"
        value={picked}
        onSelect={(option) => setPicked(option.value)}
      />
    </Dropdown>
  );
}

describe("Dropdown reopen", () => {
  test("the first render of a reopened list shows the new selection", async () => {
    const user = setupUser();
    const onOpenCommit = jest.fn();
    render(<ReopenHarness onOpenCommit={onOpenCommit} />);
    const trigger = screen.getByRole("button", { name: "Fruit" });

    await user.click(trigger);
    await user.click(screen.getByRole("option", { name: /Pear/ }));
    expect(trigger).toHaveAttribute("aria-expanded", "false");

    onOpenCommit.mockClear();
    await user.click(trigger);
    // The snapshot kept for the close animation must not show on the next
    // open: it holds the selection from before the pick.
    expect(onOpenCommit).toHaveBeenCalledTimes(1);
    expect(onOpenCommit).toHaveBeenCalledWith([
      expect.stringContaining("Pear"),
    ]);
  });
});

describe("Dropdown pinned rows", () => {
  test("a pinned row stays while a search is on, in a group too", async () => {
    const user = setupUser();
    const items: DropdownItem[] = [
      { kind: "option", value: "all", title: "All", pinned: true },
      { kind: "option", value: "apple", title: "Apple" },
      {
        kind: "group",
        title: "More",
        items: [
          { kind: "option", value: "new", title: "New", pinned: true },
          { kind: "option", value: "pear", title: "Pear" },
        ],
      },
    ];
    render(<Harness items={items} />);
    await user.type(screen.getByRole("combobox", { name: "Fruit" }), "pe");
    expect(
      screen.getAllByRole("option").map((option) => option.textContent)
    ).toEqual(["All", "New", "Pear"]);
  });
});

describe("Dropdown groups", () => {
  test("ArrowRight unfolds a title and enters it", async () => {
    const user = setupUser();
    render(<ButtonPickerHarness />);
    await user.click(screen.getByRole("button", { name: "Fruit" }));
    await user.keyboard("{ArrowDown}{ArrowDown}");
    const title = screen.getByRole("button", { name: /Citrus/ });
    expect(title).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("option", { name: "Lemon" })).toBeNull();

    await user.keyboard("{ArrowRight}");
    expect(title).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("option", { name: "Lemon" })).toBeInTheDocument();

    await user.keyboard("{ArrowRight}");
    expect(highlighted()).toEqual(["Lemon"]);
  });

  test("a type-in keeps ArrowRight for its caret", async () => {
    const user = setupUser();
    render(<Harness />);
    const trigger = screen.getByRole("combobox", { name: "Fruit" });
    await user.type(trigger, "lem");
    await user.keyboard("{ArrowDown}");
    const title = screen.getByRole("button", { name: /Citrus/ });
    expect(title).toHaveAttribute("data-interaction", "hover");
    await user.keyboard("{ArrowRight}");
    expect(title).toHaveAttribute("data-interaction", "hover");
    expect(highlighted()).toEqual([]);
  });
});

describe("Dropdown menu", () => {
  test("a button trigger toggles a menu, with menu semantics", async () => {
    const user = setupUser();
    render(<MenuHarness onAction={jest.fn()} onToggle={jest.fn()} />);
    const trigger = screen.getByRole("button", { name: "Actions" });
    expect(trigger).toHaveAttribute("aria-haspopup", "menu");
    expect(trigger).not.toHaveAttribute("role", "combobox");

    await user.click(trigger);
    expect(trigger).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("menu", { name: "Actions" })).toBeInTheDocument();
    expect(
      screen.getByRole("menuitem", { name: "Rename" })
    ).toBeInTheDocument();
    expect(
      screen.getByRole("menuitemcheckbox", { name: "Pinned" })
    ).toHaveAttribute("aria-checked", "false");

    await user.click(trigger);
    expect(trigger).toHaveAttribute("aria-expanded", "false");
  });

  test("an action closes the menu; a toggle flips and stays open", async () => {
    const user = setupUser();
    const onAction = jest.fn();
    const onToggle = jest.fn();
    render(<MenuHarness onAction={onAction} onToggle={onToggle} />);
    const trigger = screen.getByRole("button", { name: "Actions" });

    await user.click(trigger);
    await user.click(screen.getByRole("menuitemcheckbox", { name: "Pinned" }));
    expect(onToggle).toHaveBeenCalledWith(true);
    expect(trigger).toHaveAttribute("aria-expanded", "true");
    expect(
      screen.getByRole("menuitemcheckbox", { name: "Pinned" })
    ).toHaveAttribute("aria-checked", "true");

    await user.click(screen.getByRole("menuitem", { name: "Rename" }));
    expect(onAction).toHaveBeenCalledTimes(1);
    expect(trigger).toHaveAttribute("aria-expanded", "false");
  });

  test("a custom row is a keyboard stop and ArrowRight reaches its secondary control", async () => {
    const user = setupUser();
    const onSecondary = jest.fn();
    render(
      <MenuHarness
        onAction={jest.fn()}
        onToggle={jest.fn()}
        onSecondary={onSecondary}
      />
    );
    const trigger = screen.getByRole("button", { name: "Actions" });
    await user.click(trigger);
    await user.keyboard("{ArrowDown}{ArrowDown}{ArrowDown}");
    const custom = screen.getByRole("menuitem", { name: "Settings" });
    expect(custom).toHaveAttribute("data-highlighted", "true");
    expect(trigger).toHaveAttribute("aria-activedescendant", custom.id);

    await user.keyboard("{ArrowRight}");
    expect(onSecondary).toHaveBeenCalledTimes(1);
    expect(trigger).toHaveAttribute("aria-expanded", "true");
  });

  test("Tab closes a button-triggered menu and lets focus move on", async () => {
    const user = setupUser();
    render(<MenuHarness onAction={jest.fn()} onToggle={jest.fn()} />);
    const trigger = screen.getByRole("button", { name: "Actions" });
    await user.click(trigger);
    await user.keyboard("{ArrowDown}");
    expect(trigger).toHaveAttribute("aria-expanded", "true");

    await user.keyboard("{Tab}");
    expect(trigger).toHaveAttribute("aria-expanded", "false");
    expect(trigger).not.toHaveFocus();
  });

  test("letters type ahead to the row they start", async () => {
    const user = setupUser();
    render(<MenuHarness onAction={jest.fn()} onToggle={jest.fn()} />);
    const trigger = screen.getByRole("button", { name: "Actions" });
    await user.click(trigger);
    await user.keyboard("p");
    expect(
      screen.getByRole("menuitemcheckbox", { name: "Pinned" })
    ).toHaveAttribute("data-interaction", "hover");
    expect(trigger).toHaveAttribute("aria-expanded", "true");
  });

  test("a menu rejects option rows at the type level", () => {
    const items: DropdownMenuItem[] = [
      // @ts-expect-error an option needs a picker (a `value`)
      { kind: "option", value: "apple", title: "Apple" },
    ];
    expect(items).toHaveLength(1);
  });
});

interface ViewsHarnessProps {
  onRun: (id: string) => void;
  /** The Apps row pushes only when this is set, else it runs `auth`. */
  authed?: boolean;
  rootSearch?: boolean;
}

/**
 * A menu whose Skills row leads to a view with its own search and a Back
 * row, and whose Apps row decides at runtime whether to push a view.
 */
function ViewsHarness({
  onRun,
  authed = false,
  rootSearch,
}: ViewsHarnessProps) {
  const skills: DropdownView = {
    key: "skills",
    search: { placeholder: "Search skills" },
    items: [
      {
        kind: "action",
        id: "back",
        title: "Back",
        onSelect: (views) => views.pop(),
      },
      {
        kind: "action",
        id: "write",
        title: "Write",
        onSelect: () => onRun("write"),
      },
      {
        kind: "action",
        id: "review",
        title: "Review",
        onSelect: () => onRun("review"),
      },
      {
        kind: "action",
        id: "wrap",
        title: "Wrap up",
        onSelect: (views) =>
          views.push({
            key: "wrap",
            items: [
              {
                kind: "action",
                id: "back",
                title: "Back",
                onSelect: (nested) => nested.pop(),
              },
              {
                kind: "action",
                id: "extra",
                title: "Extra",
                onSelect: () => onRun("extra"),
              },
            ],
          }),
      },
    ],
  };
  const apps: DropdownView = {
    key: "apps",
    items: [
      {
        kind: "action",
        id: "slack",
        title: "Slack",
        onSelect: () => onRun("slack"),
      },
    ],
  };
  const items: DropdownMenuItem[] = [
    {
      kind: "action",
      id: "rename",
      title: "Rename",
      onSelect: () => onRun("rename"),
    },
    {
      kind: "custom",
      id: "skills",
      keywords: ["Skills"],
      onActivate: (views) => views.push(skills),
      onSecondary: (views) => views.push(skills),
      render: ({ highlighted, props }) => (
        <div data-interaction={highlighted ? "hover" : "rest"} {...props}>
          Skills
        </div>
      ),
    },
    {
      kind: "action",
      id: "apps",
      title: "Apps",
      onSelect: (views) => (authed ? views.push(apps) : onRun("auth")),
    },
  ];
  return (
    <Dropdown>
      <Dropdown.Trigger asChild>
        <button type="button">Actions</button>
      </Dropdown.Trigger>
      <Dropdown.Data
        label="Actions"
        items={items}
        search={rootSearch ? { placeholder: "Search actions" } : undefined}
      />
    </Dropdown>
  );
}

function menuItem(name: string) {
  return screen.getByRole("menuitem", { name });
}

describe("Dropdown views", () => {
  test("a row pushes a view over the rows and a row in it pops back", async () => {
    const user = setupUser();
    render(<ViewsHarness onRun={jest.fn()} />);
    const trigger = screen.getByRole("button", { name: "Actions" });
    await user.click(trigger);

    await user.click(menuItem("Skills"));
    expect(trigger).toHaveAttribute("aria-expanded", "true");
    expect(menuItem("Write")).toBeInTheDocument();
    expect(screen.queryByRole("menuitem", { name: "Rename" })).toBeNull();

    await user.click(menuItem("Back"));
    expect(trigger).toHaveAttribute("aria-expanded", "true");
    expect(menuItem("Rename")).toBeInTheDocument();
    expect(screen.queryByRole("menuitem", { name: "Write" })).toBeNull();
  });

  test("ArrowRight opens a page through onSecondary; Escape leaves the view, then closes", async () => {
    const user = setupUser();
    render(<ViewsHarness onRun={jest.fn()} />);
    const trigger = screen.getByRole("button", { name: "Actions" });
    await user.click(trigger);
    await user.keyboard("{ArrowDown}{ArrowDown}");
    expect(menuItem("Skills")).toHaveAttribute("data-interaction", "hover");

    await user.keyboard("{ArrowRight}");
    // The keyboard lands on the view's first row; its search field has focus.
    expect(menuItem("Back")).toHaveAttribute("data-interaction", "hover");
    expect(
      screen.getByRole("searchbox", { name: "Search skills" })
    ).toHaveFocus();

    await user.keyboard("{Escape}");
    expect(menuItem("Skills")).toHaveAttribute("data-interaction", "hover");
    expect(trigger).toHaveFocus();
    expect(trigger).toHaveAttribute("aria-expanded", "true");

    await user.keyboard("{Escape}");
    expect(trigger).toHaveAttribute("aria-expanded", "false");
  });

  test("a handler decides whether to push; a row that does not push closes as usual", async () => {
    const user = setupUser();
    const onRun = jest.fn();
    const { rerender } = render(<ViewsHarness onRun={onRun} />);
    const trigger = screen.getByRole("button", { name: "Actions" });
    await user.click(trigger);
    await user.click(menuItem("Apps"));
    expect(onRun).toHaveBeenCalledWith("auth");
    expect(trigger).toHaveAttribute("aria-expanded", "false");

    rerender(<ViewsHarness onRun={onRun} authed />);
    await user.click(trigger);
    await user.click(menuItem("Apps"));
    // Pushing keeps the list open, with no `keepOpen` needed.
    expect(trigger).toHaveAttribute("aria-expanded", "true");
    expect(menuItem("Slack")).toBeInTheDocument();
  });

  test("each view's search is its own and keeps its text while on the stack", async () => {
    const user = setupUser();
    render(<ViewsHarness onRun={jest.fn()} rootSearch />);
    await user.click(screen.getByRole("button", { name: "Actions" }));
    await user.type(
      screen.getByRole("searchbox", { name: "Search actions" }),
      "sk"
    );
    expect(screen.queryByRole("menuitem", { name: "Rename" })).toBeNull();

    await user.click(menuItem("Skills"));
    const skillsSearch = screen.getByRole("searchbox", {
      name: "Search skills",
    });
    expect(skillsSearch).toHaveValue("");
    expect(skillsSearch).toHaveFocus();
    await user.type(skillsSearch, "wr");
    expect(menuItem("Write")).toBeInTheDocument();
    expect(screen.queryByRole("menuitem", { name: "Review" })).toBeNull();

    // A view underneath another keeps its text until it is back on top.
    await user.click(menuItem("Wrap up"));
    expect(menuItem("Extra")).toBeInTheDocument();
    await user.click(menuItem("Back"));
    expect(
      screen.getByRole("searchbox", { name: "Search skills" })
    ).toHaveValue("wr");
    expect(menuItem("Write")).toBeInTheDocument();

    await user.keyboard("{Escape}");
    // The root's text survived the view, and its field has focus again.
    const rootSearch = screen.getByRole("searchbox", {
      name: "Search actions",
    });
    expect(rootSearch).toHaveValue("sk");
    expect(rootSearch).toHaveFocus();
    expect(screen.queryByRole("menuitem", { name: "Rename" })).toBeNull();
  });

  test("closing the list resets it to the root", async () => {
    const user = setupUser();
    render(<ViewsHarness onRun={jest.fn()} />);
    const trigger = screen.getByRole("button", { name: "Actions" });
    await user.click(trigger);
    await user.click(menuItem("Skills"));
    expect(menuItem("Write")).toBeInTheDocument();

    await user.click(trigger);
    expect(trigger).toHaveAttribute("aria-expanded", "false");
    await user.click(trigger);
    expect(menuItem("Rename")).toBeInTheDocument();
    expect(screen.queryByRole("menuitem", { name: "Write" })).toBeNull();
  });
});

/** A view in the registry, rebuilt every render around a toggle's state. */
function RegistryHarness() {
  const [pinned, setPinned] = useState(false);
  const prefs: DropdownView = {
    items: [
      {
        kind: "toggle",
        id: "pin",
        title: "Pinned",
        checked: pinned,
        onCheckedChange: setPinned,
      },
    ],
  };
  const items: DropdownMenuItem[] = [
    {
      kind: "action",
      id: "prefs",
      title: "Preferences",
      onSelect: (views) => views.push("prefs"),
    },
  ];
  return (
    <Dropdown>
      <Dropdown.Trigger asChild>
        <button type="button">Actions</button>
      </Dropdown.Trigger>
      <Dropdown.Data label="Actions" items={items} views={{ prefs }} />
    </Dropdown>
  );
}

describe("Dropdown view registry", () => {
  test("a view pushed by key shows its latest rows", async () => {
    const user = setupUser();
    render(<RegistryHarness />);
    await user.click(screen.getByRole("button", { name: "Actions" }));
    await user.click(menuItem("Preferences"));
    const pin = screen.getByRole("menuitemcheckbox", { name: "Pinned" });
    expect(pin).toHaveAttribute("aria-checked", "false");

    await user.click(pin);
    expect(
      screen.getByRole("menuitemcheckbox", { name: "Pinned" })
    ).toHaveAttribute("aria-checked", "true");
  });
});

interface ListGeometry {
  /** The row's viewport top; the scroller's view spans 100–300. */
  rowTop: number;
  margin?: number;
}

/**
 * A scroller and one row with stubbed geometry: jsdom has no layout. The
 * scroller's view is 100–300 in the viewport, scrolled 50px; rows are 40px.
 */
function listGeometry({ rowTop, margin = 0 }: ListGeometry) {
  const scroller = document.createElement("div");
  scroller.className = "opal-dropdown-scroll";
  const row = document.createElement("div");
  scroller.appendChild(row);
  document.body.appendChild(scroller);
  Object.defineProperty(scroller, "clientHeight", { value: 200 });
  Object.defineProperty(scroller, "scrollTop", { value: 50, writable: true });
  scroller.getBoundingClientRect = () => new DOMRect(0, 100, 200, 200);
  row.getBoundingClientRect = () => new DOMRect(0, rowTop, 200, 40);
  const computed = window.getComputedStyle;
  jest.spyOn(window, "getComputedStyle").mockImplementation((el, pseudo) =>
    el === row
      ? Object.assign(computed(el, pseudo), {
          scrollMarginBlockStart: `${margin}px`,
          scrollMarginBlockEnd: `${margin}px`,
        })
      : computed(el, pseudo)
  );
  return { scroller, row };
}

describe("scrollWithinList", () => {
  afterEach(() => {
    jest.restoreAllMocks();
    document.body.innerHTML = "";
  });

  test("center puts the row in the middle of the view", () => {
    const { scroller, row } = listGeometry({ rowTop: 260 });
    scrollWithinList(row, "center");
    expect(scroller.scrollTop).toBe(130);
  });

  test("nearest leaves a row clear of the edges where it is", () => {
    const { scroller, row } = listGeometry({ rowTop: 150, margin: 12 });
    scrollWithinList(row, "nearest");
    expect(scroller.scrollTop).toBe(50);
  });

  test("nearest keeps a row's scroll margin clear of the bottom edge", () => {
    const { scroller, row } = listGeometry({ rowTop: 250, margin: 12 });
    scrollWithinList(row, "nearest");
    expect(scroller.scrollTop).toBe(52);
  });

  test("nearest keeps a row's scroll margin clear of the top edge", () => {
    const { scroller, row } = listGeometry({ rowTop: 90, margin: 12 });
    scrollWithinList(row, "nearest");
    expect(scroller.scrollTop).toBe(28);
  });
});

describe("Dropdown scrolling", () => {
  // Opening around the selection waits for floating-ui to place the list,
  // which never happens in jsdom; `scrollWithinList`'s own tests cover it.
  test("walking the rows never scrolls outside the list", async () => {
    jest.mocked(Element.prototype.scrollIntoView).mockClear();
    const user = setupUser();
    render(<ButtonPickerHarness />);
    await user.click(screen.getByRole("button", { name: "Fruit" }));
    await user.keyboard("{ArrowDown}{ArrowDown}{ArrowDown}{ArrowUp}");
    expect(Element.prototype.scrollIntoView).not.toHaveBeenCalled();
  });
});

test("secondary row sizing is opt-in and preserves the default typography", () => {
  const items: DropdownMenuItem[] = [
    { kind: "action", id: "files", title: "Files", onSelect: jest.fn() },
  ];
  const { rerender } = render(
    <Dropdown open>
      <Dropdown.Trigger asChild>
        <Button>Open</Button>
      </Dropdown.Trigger>
      <Dropdown.Data label="Resources" items={items} />
    </Dropdown>
  );
  expect(screen.getByText("Files")).toHaveClass("font-main-ui-body");
  rerender(
    <Dropdown open>
      <Dropdown.Trigger asChild>
        <Button>Open</Button>
      </Dropdown.Trigger>
      <Dropdown.Data label="Resources" items={items} sizePreset="secondary" />
    </Dropdown>
  );
  expect(screen.getByText("Files")).toHaveClass("font-secondary-body");
});

describe("Dropdown custom rows and view maxHeight", () => {
  test("custom row selected opens its foldable group and sets aria-selected", async () => {
    const user = setupUser();
    const items: DropdownItem[] = [
      {
        kind: "group",
        id: "first",
        title: "First",
        foldable: true,
        items: [
          {
            kind: "custom",
            id: "a",
            render: ({ props }) => <div {...props}>Alpha</div>,
          },
        ],
      },
      {
        kind: "group",
        id: "second",
        title: "Second",
        foldable: true,
        items: [
          {
            kind: "custom",
            id: "b",
            selected: true,
            render: ({ props }) => <div {...props}>Beta</div>,
          },
        ],
      },
    ];

    render(
      <Dropdown>
        <Dropdown.Trigger asChild>
          <Button>Pick</Button>
        </Dropdown.Trigger>
        <Dropdown.Data
          label="Items"
          items={items}
          value="b"
          onSelect={() => {}}
        />
      </Dropdown>
    );

    await user.click(screen.getByRole("button", { name: "Pick" }));
    expect(screen.queryByRole("option", { name: "Alpha" })).toBeNull();
    const beta = screen.getByRole("option", { name: "Beta" });
    expect(beta).toHaveAttribute("aria-selected", "true");
  });

  test("view maxHeight overrides list maxHeight and preserves folds across push/pop", async () => {
    const user = setupUser();
    const items: DropdownMenuItem[] = [
      {
        kind: "group",
        id: "g1",
        title: "Group 1",
        foldable: true,
        items: [
          {
            kind: "action",
            id: "open-detail",
            title: "Open detail",
            onSelect: (views) =>
              views.push({
                key: "detail",
                maxHeight: "none",
                items: [
                  {
                    kind: "action",
                    id: "back",
                    title: "Back",
                    onSelect: (v) => v.pop(),
                  },
                ],
              }),
          },
        ],
      },
      {
        kind: "group",
        id: "g2",
        title: "Group 2",
        foldable: true,
        items: [{ kind: "action", id: "second", title: "Second item" }],
      },
    ];

    render(
      <Dropdown>
        <Dropdown.Trigger asChild>
          <Button>Menu</Button>
        </Dropdown.Trigger>
        <Dropdown.Data label="Menu" items={items} maxHeight="20rem" />
      </Dropdown>
    );

    await user.click(screen.getByRole("button", { name: "Menu" }));
    const scroller = () =>
      document.querySelector<HTMLElement>(".opal-dropdown-scroll");

    expect(scroller()?.style.maxHeight).toBe("20rem");

    // Expand both groups, then push detail view from Group 1.
    await user.click(screen.getByText("Group 1"));
    await user.click(screen.getByText("Group 2"));
    expect(
      screen.getByRole("menuitem", { name: "Second item" })
    ).toBeInTheDocument();

    await user.click(screen.getByRole("menuitem", { name: "Open detail" }));
    expect(scroller()?.style.maxHeight).toBe("none");

    await user.click(screen.getByRole("menuitem", { name: "Back" }));
    expect(scroller()?.style.maxHeight).toBe("20rem");
    expect(
      screen.getByRole("menuitem", { name: "Second item" })
    ).toBeInTheDocument();
  });

  test("a search keeps the root view's folds across a push and pop", async () => {
    const user = setupUser();
    const items: DropdownMenuItem[] = [
      {
        kind: "group",
        id: "g1",
        title: "Group 1",
        foldable: true,
        items: [
          {
            kind: "action",
            id: "open-detail",
            title: "Open detail",
            onSelect: (views) =>
              views.push({
                key: "detail",
                items: [
                  {
                    kind: "action",
                    id: "back",
                    title: "Back",
                    onSelect: (v) => v.pop(),
                  },
                ],
              }),
          },
        ],
      },
      {
        kind: "group",
        id: "g2",
        title: "Group 2",
        foldable: true,
        items: [{ kind: "action", id: "second", title: "Second item" }],
      },
    ];

    render(
      <Dropdown>
        <Dropdown.Trigger asChild>
          <Button>Menu</Button>
        </Dropdown.Trigger>
        <Dropdown.Data
          label="Menu"
          items={items}
          search={{ placeholder: "Search menu" }}
        />
      </Dropdown>
    );

    await user.click(screen.getByRole("button", { name: "Menu" }));
    await user.type(
      screen.getByRole("searchbox", { name: "Search menu" }),
      "i"
    );
    await user.click(screen.getByText("Group 2"));
    expect(screen.queryByRole("menuitem", { name: "Second item" })).toBeNull();

    await user.click(screen.getByRole("menuitem", { name: "Open detail" }));
    await user.click(screen.getByRole("menuitem", { name: "Back" }));
    expect(screen.getByRole("menuitem", { name: "Open detail" })).toBeVisible();
    expect(screen.queryByRole("menuitem", { name: "Second item" })).toBeNull();

    // A new search starts the groups afresh: open, to show their matches.
    const search = screen.getByRole("searchbox", { name: "Search menu" });
    await user.clear(search);
    await user.type(search, "s");
    expect(screen.getByRole("menuitem", { name: "Second item" })).toBeVisible();
  });

  test("a close by the parent returns focus from the search field to the trigger", async () => {
    const user = setupUser();
    function Controlled() {
      const [open, setOpen] = useState(false);
      return (
        <Dropdown open={open} onOpenChange={setOpen}>
          <Dropdown.Trigger asChild>
            <Button>Pick</Button>
          </Dropdown.Trigger>
          <Dropdown.Data
            label="Items"
            items={[
              {
                kind: "custom",
                id: "a",
                keepOpen: true,
                onActivate: () => setOpen(false),
                render: ({ props }) => <div {...props}>Alpha</div>,
              },
            ]}
            values={new Set<string>()}
            closeOnSelect={false}
            onSelect={() => {}}
            search={{ placeholder: "Search items" }}
          />
        </Dropdown>
      );
    }
    render(<Controlled />);

    await user.click(screen.getByRole("button", { name: "Pick" }));
    expect(
      screen.getByRole("searchbox", { name: "Search items" })
    ).toHaveFocus();
    await user.click(screen.getByRole("option", { name: "Alpha" }));
    expect(screen.getByRole("button", { name: "Pick" })).toHaveFocus();
  });
});

describe("Dropdown long lists", () => {
  const options = (name: string, count: number): DropdownOption[] =>
    Array.from({ length: count }, (_, i) => ({
      kind: "option",
      value: `${name.charAt(0).toLowerCase()}${i + 1}`,
      title: `${name} ${i + 1}`,
    }));
  const people = (count: number) => options("Person", count);

  function LongList({
    items,
    values = new Set<string>(),
  }: {
    items: DropdownItem[];
    values?: ReadonlySet<string>;
  }) {
    const [query, setQuery] = useState("");
    return (
      <Dropdown>
        <Dropdown.Trigger asChild typeIn>
          <InputTypeIn
            aria-label="People"
            placeholder="People"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
        </Dropdown.Trigger>
        <Dropdown.Data
          label="People"
          items={items}
          query={query}
          values={values}
          onSelect={() => {}}
        />
      </Dropdown>
    );
  }

  const observers = new Map<Element, IntersectionObserverCallback>();
  const originalObserver = global.IntersectionObserver;

  /** The unmounted rows come near the view, as a scroll brings them. */
  function comeNear(placeholder: Element) {
    act(() =>
      observers.get(placeholder)?.(
        [{ isIntersecting: true } as IntersectionObserverEntry],
        {} as IntersectionObserver
      )
    );
  }
  const placeholders = () =>
    Array.from(document.querySelectorAll(".opal-dropdown-unmounted-rows"));

  beforeEach(() => {
    observers.clear();
    global.IntersectionObserver = class {
      private target: Element | null = null;
      constructor(private callback: IntersectionObserverCallback) {}
      observe(target: Element) {
        this.target = target;
        observers.set(target, this.callback);
      }
      disconnect() {
        if (this.target) observers.delete(this.target);
      }
    } as unknown as typeof IntersectionObserver;
  });
  afterEach(() => {
    global.IntersectionObserver = originalObserver;
  });

  test("a list of 100 rows mounts every row and adds nothing", async () => {
    const user = setupUser();
    render(<LongList items={people(100)} />);
    await user.click(screen.getByRole("combobox"));
    const options = screen.getAllByRole("option");
    expect(options).toHaveLength(100);
    expect(placeholders()).toHaveLength(0);
    expect(options[0]).not.toHaveAttribute("aria-setsize");
  });

  test("a list of 3,000 rows mounts its first rows, and more as they come near", async () => {
    const user = setupUser();
    render(<LongList items={people(3000)} />);
    await user.click(screen.getByRole("combobox"));
    expect(screen.getAllByRole("option")).toHaveLength(50);

    comeNear(placeholders()[1]!);
    expect(screen.getAllByRole("option")).toHaveLength(75);
    const row = screen.getByRole("option", { name: "Person 80" });
    expect(row).toHaveAttribute("aria-posinset", "80");
    expect(row).toHaveAttribute("aria-setsize", "3000");
  });

  test("the keyboard reaches a row that was not mounted", async () => {
    const user = setupUser();
    render(<LongList items={people(3000)} />);
    const trigger = screen.getByRole("combobox");
    await user.click(trigger);
    await user.keyboard("{ArrowUp}");
    const last = screen.getByRole("option", { name: "Person 3000" });
    expect(trigger).toHaveAttribute("aria-activedescendant", last.id);
    // Moving on leaves the rows it passed in place.
    await user.keyboard("{ArrowDown}");
    expect(last).toBeInTheDocument();
    expect(trigger).toHaveAttribute(
      "aria-activedescendant",
      screen.getByRole("option", { name: "Person 1" }).id
    );
  });

  test("the first selected row mounts with the list", async () => {
    const user = setupUser();
    render(
      <LongList items={people(3000)} values={new Set(["p1500", "p2500"])} />
    );
    await user.click(screen.getByRole("combobox"));
    expect(
      screen.getByRole("option", { name: "Person 1500", selected: true })
    ).toBeInTheDocument();
    expect(screen.queryByRole("option", { name: "Person 2500" })).toBeNull();
  });

  test("groups keep their titles, and the places run across them", async () => {
    const user = setupUser();
    render(
      <LongList
        items={[
          { kind: "group", title: "People", items: people(200) },
          {
            kind: "group",
            title: "Teams",
            items: [{ kind: "option", value: "team", title: "Design" }],
          },
        ]}
      />
    );
    await user.click(screen.getByRole("combobox"));
    expect(screen.getByText("Teams")).toBeInTheDocument();
    comeNear(placeholders().at(-1)!);
    expect(screen.getByRole("option", { name: "Design" })).toHaveAttribute(
      "aria-posinset",
      "201"
    );
  });

  test("rows stay mounted when a group above them grows", async () => {
    const user = setupUser();
    const items = (teams: number): DropdownItem[] => [
      {
        kind: "group",
        title: "Teams",
        items: options("Team", teams),
      },
      { kind: "group", title: "People", items: people(200) },
    ];
    const { rerender } = render(<LongList items={items(1)} />);
    await user.click(screen.getByRole("combobox"));
    comeNear(placeholders().at(-1)!);
    const row = screen.getByRole("option", { name: "Person 200" });

    rerender(<LongList items={items(2)} />);
    expect(screen.getByRole("option", { name: "Person 200" })).toBe(row);
  });

  test("a short list keeps its rows when a group above them makes it long", async () => {
    const user = setupUser();
    const items = (teams: number): DropdownItem[] => [
      { kind: "group", title: "Teams", items: options("Team", teams) },
      { kind: "group", title: "People", items: options("Person", 30) },
    ];
    const { rerender } = render(<LongList items={items(60)} />);
    await user.click(screen.getByRole("combobox"));
    const row = screen.getByRole("option", { name: "Person 30" });

    rerender(<LongList items={items(100)} />);
    expect(screen.getByRole("option", { name: "Person 30" })).toBe(row);
  });

  test("a search that leaves a short list mounts all of it", async () => {
    const user = setupUser();
    render(<LongList items={people(3000)} />);
    await user.click(screen.getByRole("combobox"));
    await user.keyboard("Person 299");
    expect(screen.getAllByRole("option")).toHaveLength(11);
    expect(placeholders()).toHaveLength(0);
  });

  test("a list that pages in past the limit keeps its rows mounted", async () => {
    const user = setupUser();
    const { rerender } = render(<LongList items={people(100)} />);
    await user.click(screen.getByRole("combobox"));
    const row = screen.getByRole("option", { name: "Person 80" });
    rerender(<LongList items={people(200)} />);
    expect(screen.getAllByRole("option")).toHaveLength(100);
    expect(screen.getByRole("option", { name: "Person 80" })).toBe(row);
    expect(placeholders()).toHaveLength(4);
  });
});
