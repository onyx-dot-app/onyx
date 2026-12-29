import { createPortal } from "react-dom";
import {
  act,
  fireEvent,
  render,
  screen,
  userEvent,
  waitFor,
} from "@tests/setup/test-utils";
import { Table, type TableColumn } from "@opal/components";
import { SvgUser } from "@opal/icons";

interface Row {
  id: string;
  name: string;
}

const ROWS: Row[] = ["a", "b", "c"].map((id) => ({ id, name: `Row ${id}` }));
const COLUMNS: TableColumn<Row>[] = [
  { kind: "data", field: "name", title: "Name" },
];

function renderTable(props: Partial<Parameters<typeof Table<Row>>[0]>) {
  const { container } = render(
    <Table
      items={ROWS}
      columns={COLUMNS}
      getRowId={(row) => row.id}
      {...props}
    />
  );
  return {
    footer: container.querySelector(".table-footer"),
    header: container.querySelector("thead"),
  };
}

describe("Table header, footer and paging", () => {
  it("shows every row and no footer by default", () => {
    const { footer } = renderTable({});
    expect(screen.getAllByText(/^Row /)).toHaveLength(3);
    expect(footer).toBeNull();
  });

  it("brings the footer when the rows fill more than one page", () => {
    const { footer } = renderTable({ pageSize: 2 });
    expect(screen.getAllByText(/^Row /)).toHaveLength(2);
    expect(footer).not.toBeNull();
  });

  it("goes back to the last page when the caller's rows shrink", () => {
    const { rerender } = render(
      <Table
        items={ROWS}
        columns={COLUMNS}
        getRowId={(row) => row.id}
        pageSize={2}
      />
    );
    fireEvent.click(screen.getByRole("button", { name: "Next page" }));
    expect(screen.getByText("Row c")).toBeInTheDocument();

    rerender(
      <Table
        items={ROWS.slice(0, 1)}
        columns={COLUMNS}
        getRowId={(row) => row.id}
        pageSize={2}
      />
    );
    expect(screen.getByText("Row a")).toBeInTheDocument();
  });

  it("shows every row with pageSize false, even with a footer", () => {
    renderTable({ pageSize: false, footer: true });
    expect(screen.getAllByText(/^Row /)).toHaveLength(3);
  });

  it("shows the default footer with footer true", () => {
    const { footer } = renderTable({ footer: true });
    expect(footer).not.toBeNull();
  });

  it("hides the header row with header false", () => {
    expect(renderTable({}).header?.querySelector("tr")).not.toBeNull();
    expect(
      renderTable({ header: false }).header?.querySelector("tr") ?? null
    ).toBeNull();
  });
});

describe("Table row context menu", () => {
  it("passes the row and the event of a right-click", () => {
    const onRowContextMenu = jest.fn();
    render(
      <Table
        items={ROWS}
        columns={COLUMNS}
        getRowId={(row) => row.id}
        onRowContextMenu={onRowContextMenu}
      />
    );
    fireEvent.contextMenu(screen.getByText("Row b"));
    expect(onRowContextMenu).toHaveBeenCalledWith(
      ROWS[1],
      expect.objectContaining({ type: "contextmenu" })
    );
  });

  it("ignores a right-click on content that a cell portals out", () => {
    const onRowContextMenu = jest.fn();
    renderTable({
      columns: [
        ...COLUMNS,
        {
          kind: "display",
          id: "menu",
          title: "Menu",
          width: { weight: 20 },
          cell: (row) =>
            row.id === "a" && createPortal(<p>Row menu</p>, document.body),
        },
      ],
      onRowContextMenu,
    });
    fireEvent.contextMenu(screen.getByText("Row menu"));
    expect(onRowContextMenu).not.toHaveBeenCalled();
  });
});

describe("Table selection", () => {
  it("single-select ignores a click on an ineligible row", () => {
    const onSelectionChange = jest.fn();
    render(
      <Table
        items={ROWS}
        columns={[
          {
            kind: "qualifier",
            selectDisabledReason: (row) => (row.id === "b" ? "Locked" : null),
          },
          ...COLUMNS,
        ]}
        getRowId={(row) => row.id}
        selectionBehavior="single-select"
        onSelectionChange={onSelectionChange}
      />
    );
    fireEvent.click(screen.getByText("Row b"));
    expect(onSelectionChange).not.toHaveBeenCalled();
    fireEvent.click(screen.getByText("Row a"));
    expect(onSelectionChange).toHaveBeenLastCalledWith(new Set(["a"]));
  });

  it("single-select picks one row with a radio, not a checkbox", () => {
    const onSelectionChange = jest.fn();
    render(
      <Table
        items={ROWS}
        columns={[
          {
            kind: "qualifier",
            content: "icon",
            icon: () => SvgUser,
            selectLabel: (row) => `Pick ${row.name}`,
            selectDisabledReason: (row) => (row.id === "b" ? "Locked" : null),
          },
          ...COLUMNS,
        ]}
        getRowId={(row) => row.id}
        selectionBehavior="single-select"
        values={new Set(["a"])}
        onSelectionChange={onSelectionChange}
      />
    );
    expect(screen.queryByRole("checkbox")).toBeNull();
    expect(screen.getByRole("radio", { name: "Pick Row a" })).toBeChecked();
    const locked = screen.getByRole("radio", { name: "Pick Row b" });
    expect(locked).toHaveAttribute("aria-disabled", "true");
    expect(locked).toHaveAccessibleDescription("Locked");
    fireEvent.click(locked);
    expect(onSelectionChange).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("radio", { name: "Pick Row c" }));
    expect(onSelectionChange).toHaveBeenLastCalledWith(new Set(["c"]));
  });

  it("disables Select all when no row can be selected", () => {
    render(
      <Table
        items={ROWS}
        columns={[
          { kind: "qualifier", selectDisabledReason: () => "Locked" },
          ...COLUMNS,
        ]}
        getRowId={(row) => row.id}
        selectionBehavior="multi-select"
      />
    );
    expect(
      screen.getByRole("checkbox", { name: "Select all" })
    ).toHaveAttribute("aria-disabled", "true");
  });

  it("disables Select all when the search hides every row that can be selected", () => {
    render(
      <Table
        items={ROWS}
        columns={[
          {
            kind: "qualifier",
            selectDisabledReason: (row: Row) =>
              row.id === "a" ? null : "Locked",
          },
          ...COLUMNS,
        ]}
        getRowId={(row) => row.id}
        selectionBehavior="multi-select"
        query="Row b"
      />
    );
    expect(
      screen.getByRole("checkbox", { name: "Select all" })
    ).toHaveAttribute("aria-disabled", "true");
  });

  it("shows why a row cannot be selected", async () => {
    const user = userEvent.setup();
    render(
      <Table
        items={ROWS}
        columns={[
          {
            kind: "qualifier",
            selectLabel: (row) => `Select ${row.name}`,
            selectDisabledReason: (row) =>
              row.id === "b" ? "Row b is locked." : null,
          },
          ...COLUMNS,
        ]}
        getRowId={(row) => row.id}
        selectionBehavior="multi-select"
      />
    );

    const blocked = screen.getByRole("checkbox", { name: "Select Row b" });
    expect(blocked).toHaveAttribute("aria-disabled", "true");
    expect(blocked).toHaveAccessibleDescription("Row b is locked.");
    expect(
      screen.getByRole("checkbox", { name: "Select Row a" })
    ).not.toHaveAccessibleDescription();

    await user.hover(blocked);
    await waitFor(() => {
      expect(screen.getByRole("tooltip")).toHaveTextContent("Row b is locked.");
    });
  });

  it("lets the keyboard reach the reason of a row that cannot be selected", async () => {
    const user = userEvent.setup();
    const onSelectionChange = jest.fn();
    render(
      <Table
        items={ROWS}
        columns={[
          {
            kind: "qualifier",
            content: "icon",
            icon: () => SvgUser,
            selectLabel: (row) => `Select ${row.name}`,
            selectDisabledReason: (row) =>
              row.id === "b" ? "Row b is locked." : null,
          },
          ...COLUMNS,
        ]}
        getRowId={(row) => row.id}
        selectionBehavior="multi-select"
        onSelectionChange={onSelectionChange}
      />
    );

    const blocked = screen.getByRole("checkbox", { name: "Select Row b" });
    for (let step = 0; step < 10 && document.activeElement !== blocked; step++)
      await user.tab();
    expect(blocked).toHaveFocus();
    expect(blocked).toHaveAttribute("aria-disabled", "true");
    await waitFor(() => {
      expect(screen.getByRole("tooltip")).toHaveTextContent("Row b is locked.");
    });

    await user.keyboard(" ");
    await user.keyboard("{Enter}");
    expect(onSelectionChange).not.toHaveBeenCalled();
    expect(blocked).toHaveAttribute("aria-checked", "false");
  });

  it("keeps a focused checkbox focused when its row's reason comes and goes", () => {
    function renderWithReason(reason: string | null) {
      return (
        <Table
          items={ROWS}
          columns={[
            {
              kind: "qualifier",
              selectLabel: (row) => `Select ${row.name}`,
              selectDisabledReason: (row) => (row.id === "b" ? reason : null),
            },
            ...COLUMNS,
          ]}
          getRowId={(row) => row.id}
          selectionBehavior="multi-select"
        />
      );
    }
    const { rerender } = render(renderWithReason("Row b is locked."));
    const checkbox = screen.getByRole("checkbox", { name: "Select Row b" });
    act(() => checkbox.focus());

    rerender(renderWithReason(null));
    expect(checkbox).toHaveFocus();
    expect(checkbox).not.toHaveAttribute("aria-disabled");

    rerender(renderWithReason("Row b is locked."));
    expect(checkbox).toHaveFocus();
    expect(checkbox).toHaveAttribute("aria-disabled", "true");
  });
});

describe("Table sorting", () => {
  it("names each sort button, sets aria-sort and keeps the active arrow shown", async () => {
    const user = userEvent.setup();
    renderTable({});
    const header = screen.getByRole("columnheader", { name: "Name" });
    const sort = screen.getByRole("button", { name: "Sort by Name" });
    const arrow = sort.closest(".table-head-sort");
    expect(header).toHaveAttribute("aria-sort", "none");
    // Unsorted, the arrow shows only on hover.
    expect(arrow).toHaveClass("opacity-0");

    await user.click(sort);
    expect(header).toHaveAttribute("aria-sort", "ascending");
    expect(arrow).not.toHaveClass("opacity-0");
    expect(
      screen.getAllByText(/^Row /).map((cell) => cell.textContent)
    ).toEqual(["Row a", "Row b", "Row c"]);

    await user.click(sort);
    expect(header).toHaveAttribute("aria-sort", "descending");
    expect(arrow).not.toHaveClass("opacity-0");
    expect(
      screen.getAllByText(/^Row /).map((cell) => cell.textContent)
    ).toEqual(["Row c", "Row b", "Row a"]);
  });

  it("sets no aria-sort on a column that does not sort", () => {
    renderTable({
      columns: [
        { kind: "data", field: "name", title: "Name", sortable: false },
      ],
    });
    expect(
      screen.getByRole("columnheader", { name: "Name" })
    ).not.toHaveAttribute("aria-sort");
    expect(
      screen.queryByRole("button", { name: "Sort by Name" })
    ).not.toBeInTheDocument();
  });
});

describe("Table with a server-side source", () => {
  function serverTable(
    query: string,
    serverSide: Partial<
      NonNullable<Parameters<typeof Table<Row>>[0]["serverSide"]>
    >
  ) {
    return (
      <Table
        items={ROWS}
        columns={COLUMNS}
        getRowId={(row) => row.id}
        pageSize={5}
        query={query}
        serverSide={{
          totalItems: 15,
          isLoading: false,
          onSortingChange: jest.fn(),
          onPaginationChange: jest.fn(),
          onQueryChange: jest.fn(),
          ...serverSide,
        }}
      />
    );
  }

  it("starts a new query at the first page when the total also shrinks", () => {
    const onPaginationChange = jest.fn();
    const { rerender } = render(serverTable("", { onPaginationChange }));
    fireEvent.click(screen.getByRole("button", { name: "Next page" }));
    fireEvent.click(screen.getByRole("button", { name: "Next page" }));
    expect(onPaginationChange).toHaveBeenLastCalledWith(2, 5);

    rerender(serverTable("plan", { onPaginationChange, totalItems: 10 }));
    expect(onPaginationChange).toHaveBeenLastCalledWith(0, 5);
  });

  it("lets a sort be cleared once the source allows it", () => {
    const { rerender } = render(
      serverTable("", { enableSortingRemoval: false })
    );
    rerender(serverTable("", { enableSortingRemoval: true }));
    const sort = screen.getByRole("button", { name: "Sort by Name" });
    for (let click = 0; click < 3; click++) fireEvent.click(sort);
    expect(screen.getByRole("columnheader", { name: "Name" })).toHaveAttribute(
      "aria-sort",
      "none"
    );
  });
});

describe("Table column widths", () => {
  afterEach(() => jest.restoreAllMocks());

  it("keeps a data column at its minimum width in a narrow table", () => {
    jest
      .spyOn(HTMLElement.prototype, "clientWidth", "get")
      .mockReturnValue(300);
    render(
      <Table
        items={[{ id: "a", name: "Row a", owner: "Ada" }]}
        columns={[
          { kind: "data", field: "name", title: "Name", minWidth: 200 },
          { kind: "data", field: "owner", title: "Owner" },
        ]}
        getRowId={(row) => row.id}
      />
    );
    expect(screen.getByRole("columnheader", { name: "Name" })).toHaveStyle({
      width: "200px",
    });
  });

  it("keeps every column at or above its minimum width after rounding", () => {
    jest
      .spyOn(HTMLElement.prototype, "clientWidth", "get")
      .mockReturnValue(493);
    const columns: [string, number, number][] = [
      ["A", 23, 88],
      ["B", 15, 60],
      ["C", 9, 88],
      ["D", 16, 120],
    ];
    render(
      <Table
        items={[{ id: "a", A: "1", B: "2", C: "3", D: "4" }]}
        columns={columns.map(([title, weight, minWidth]) => ({
          kind: "data" as const,
          id: title,
          title,
          value: (row: Record<string, string>) => row[title],
          weight,
          minWidth,
        }))}
        getRowId={(row) => row.id}
      />
    );
    for (const [title, , minWidth] of columns) {
      const width = parseFloat(
        screen.getByRole("columnheader", { name: title }).style.width
      );
      expect(width).toBeGreaterThanOrEqual(minWidth);
    }
  });
});

describe("Table cells", () => {
  it("keeps a cell's elements when the caller renders again with new column functions", () => {
    const columns = (): TableColumn<Row>[] => [
      {
        kind: "data",
        id: "name",
        title: "Name",
        value: (row) => row.name,
        cell: (_value, row) => <span>{row.name}</span>,
      },
      {
        kind: "display",
        id: "open",
        title: "Open",
        width: { weight: 20, minWidth: 80 },
        cell: (row) => <button type="button">Open {row.name}</button>,
      },
    ];
    const { rerender } = render(
      <Table items={ROWS} columns={columns()} getRowId={(row) => row.id} />
    );
    const name = screen.getByText("Row a");
    const button = screen.getByRole("button", { name: "Open Row a" });
    rerender(
      <Table items={ROWS} columns={columns()} getRowId={(row) => row.id} />
    );
    expect(name).toBeInTheDocument();
    expect(button).toBeInTheDocument();
  });
});

describe("Table row click", () => {
  const withButton: TableColumn<Row>[] = [
    ...COLUMNS,
    {
      kind: "display",
      id: "action",
      title: "",
      width: { weight: 20 },
      cell: (row) => <button type="button">Act on {row.name}</button>,
    },
  ];

  it("opens a row on a click on the row but not on a control in it", async () => {
    const onRowClick = jest.fn();
    renderTable({
      columns: withButton,
      onRowClick,
      getRowLabel: (row) => `Open ${row.name}`,
    });
    const user = userEvent.setup();

    await user.click(screen.getByRole("button", { name: "Act on Row a" }));
    expect(onRowClick).not.toHaveBeenCalled();

    await user.click(screen.getByText("Row a"));
    expect(onRowClick).toHaveBeenCalledWith(ROWS[0]);
  });
});

describe("Table truncate", () => {
  it("keeps a long text of a display column from widening the table", () => {
    render(
      <Table
        items={ROWS}
        getRowId={(row) => row.id}
        columns={[
          {
            kind: "display",
            id: "cut",
            title: "Cut",
            width: { weight: 50 },
            truncate: true,
            cell: (row) => <span>{`cut ${row.id}`}</span>,
          },
          {
            kind: "display",
            id: "wide",
            title: "Wide",
            width: { weight: 50 },
            cell: (row) => <span>{`wide ${row.id}`}</span>,
          },
        ]}
      />
    );

    // A cell with no width of its own takes the width of its column.
    expect(screen.getByText("cut a").parentElement).toHaveClass(
      "w-0",
      "min-w-full"
    );
    expect(screen.getByText("wide a").parentElement).not.toHaveClass("w-0");
  });
});
