import { act, render, screen } from "@tests/setup/test-utils";
import { makeMemberIntegration } from "@tests/setup/memberIntegrationTestUtils";
import type { DropdownMenuItem, DropdownViews } from "@opal/components";
import { useMcpContextMenu } from "@/sections/input/McpContextMenu";
import type { McpContext } from "@/lib/integrations/types";
import { useMcpContext, useMcpContextActions } from "@/lib/integrations/hooks";

jest.mock("@/lib/integrations/hooks", () => ({
  ...jest.requireActual("@/lib/integrations/hooks"),
  useMcpContext: jest.fn(),
  useMcpContextActions: jest.fn(),
  useMcpCompletion: jest.fn(() => ({ data: undefined })),
}));

const SERVER = makeMemberIntegration({ id: 3, name: "Everything" });

const CONTEXT: McpContext = {
  integration_id: 3,
  integration_name: "Everything",
  resources: [],
  resource_templates: [],
  prompts: [
    {
      name: "summarize",
      title: "Summarize",
      description: null,
      arguments: [
        { name: "constructor", title: null, description: null, required: true },
      ],
    },
  ],
  completions: false,
  protocol_version: "2026-07-28",
};

type Menu = ReturnType<typeof useMcpContextMenu>;

function Harness({
  scope,
  onMenu,
}: {
  scope: string;
  onMenu: (menu: Menu) => void;
}) {
  const menu = useMcpContextMenu({
    agentId: 1,
    enabled: true,
    scope,
    currentScope: () => scope,
    onAttachFiles: () => undefined,
    onInsertPrompt: () => undefined,
  });
  onMenu(menu);
  return <>{menu.modal}</>;
}

function action(items: DropdownMenuItem[], id: string): DropdownMenuItem {
  for (const item of items) {
    if (item.kind === "action" && item.id === id) return item;
    if (item.kind === "group") {
      const found = item.items.find(
        (child) => child.kind === "action" && child.id === id
      );
      if (found) return found;
    }
  }
  throw new Error(`No menu item ${id}`);
}

function select(item: DropdownMenuItem) {
  if (item.kind !== "action") throw new Error("Not an action");
  const views: DropdownViews = {
    push: () => undefined,
    pop: () => undefined,
    close: () => undefined,
  };
  act(() => item.onSelect?.(views));
}

beforeEach(() => {
  jest.mocked(useMcpContextActions).mockReturnValue({
    servers: [SERVER],
    attachResource: jest.fn(),
    runPrompt: jest.fn(),
  });
  jest
    .mocked(useMcpContext)
    .mockReturnValue({ data: CONTEXT } as ReturnType<typeof useMcpContext>);
});

/** Opens the argument dialog of the prompt, in chat "a". */
function openDialog() {
  let menu: Menu | undefined;
  const onMenu = (next: Menu) => {
    menu = next;
  };
  const view = render(<Harness scope="a" onMenu={onMenu} />);
  select(action(menu!.items, "mcp-server-3"));
  select(action(menu!.views["mcp-3"]!.items, "prompt-summarize"));
  return { view, onMenu };
}

test("a required argument named like an object property must be filled", () => {
  openDialog();
  expect(screen.getByRole("button", { name: "Use Prompt" })).toBeDisabled();
});

test("a chat or agent change closes the argument dialog", () => {
  const { view, onMenu } = openDialog();
  expect(screen.getByRole("dialog")).toBeInTheDocument();

  view.rerender(<Harness scope="b" onMenu={onMenu} />);

  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
});
