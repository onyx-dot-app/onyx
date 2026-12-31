# Table

Config-driven table component with sorting, pagination, column visibility,
row selection, drag-and-drop reordering, and server-side mode.

## Usage

Columns are plain literals told apart by `kind`, the same shape as Dropdown
items. Annotate the array as `TableColumn<TData>[]` so each `cell` gets its
field's type.

```tsx
import { Table, type TableColumn } from "@opal/components";
import { SvgUser } from "@opal/icons";

interface User {
  id: string;
  email: string;
  name: string | null;
  status: "active" | "invited";
}

const columns: TableColumn<User>[] = [
  { kind: "qualifier", content: "icon", icon: () => SvgUser },
  {
    kind: "data",
    field: "email",
    title: "Name",
    weight: 22,
    cell: (email, row) => <span>{row.name ?? email}</span>,
  },
  {
    kind: "data",
    field: "status",
    title: "Status",
    weight: 14,
    cell: (status) => <span>{status}</span>,
  },
  { kind: "actions" },
];

function UsersTable({ users }: { users: User[] }) {
  return (
    <Table
      label="Users"
      items={users}
      columns={columns}
      getRowId={(r) => r.id}
      pageSize={10}
      footer={{}}
    />
  );
}
```

## Props

| Prop                      | Type                                               | Default                            | Description                                                                                                          |
| ------------------------- | -------------------------------------------------- | ---------------------------------- | -------------------------------------------------------------------------------------------------------------------- |
| `items`                   | `TData[]`                                          | required                           | The rows                                                                                                             |
| `columns`                 | `TableColumn<TData>[]`                             | required                           | The columns, in order (see [Columns](#columns))                                                                      |
| `getRowId`                | `(row: TData) => string`                           | required                           | Unique row identifier                                                                                                |
| `label`                   | `string`                                           | —                                  | The table's accessible name                                                                                          |
| `pageSize`                | `number \| false`                                  | `10` with a footer, else every row | Rows per page; `false` shows every row. Paging always brings the footer                                              |
| `size`                    | `2.25 \| 2.75`                                     | `2.75`                             | Each body row's height in rem: 36px or 44px                                                                          |
| `footer`                  | `boolean \| DataTableFooterConfig`                 | —                                  | `true` for the default footer, or its configuration (mode is derived from `selectionBehavior`)                       |
| `appearance`              | `"cards" \| "list"`                                | `"cards"`                          | `"list"` rests the rows on the page with a divider between them; they tint only on hover and selection               |
| `revealControls`          | `boolean`                                          | `false`                            | Hides the select-all checkbox and the row actions until the row is hovered, focused or selected, or its menu is open |
| `selectionBehavior`       | `"no-select" \| "single-select" \| "multi-select"` | `"no-select"`                      | Row selection behavior                                                                                               |
| `values`                  | `ReadonlySet<string>`                              | —                                  | The selected row IDs. Given, the selection is controlled                                                             |
| `onSelectionChange`       | `(values: ReadonlySet<string>) => void`            | —                                  | Called with the next selection                                                                                       |
| `initialViewSelected`     | `boolean`                                          | `false`                            | Start filtered to `values`, when it is non-empty at mount                                                            |
| `initialSorting`          | `SortingState`                                     | —                                  | Initial sort state                                                                                                   |
| `initialColumnVisibility` | `VisibilityState`                                  | —                                  | Initial column visibility                                                                                            |
| `draggable`               | `DataTableDraggableConfig`                         | —                                  | Enable drag-and-drop reordering                                                                                      |
| `onRowClick`              | `(row: TData) => void`                             | —                                  | Row click handler. A click on a control in the row, or on content that it portals out, does not call it              |
| `onRowContextMenu`        | `(row: TData, event: MouseEvent) => void`          | —                                  | A right-click or long press on a row; call `event.preventDefault()` to show your own menu                            |
| `canClickRow`             | `(row: TData) => boolean`                          | —                                  | With `onRowClick`, rows that return false get no hover, focus or click; a selectable table selects them              |
| `getRowLabel`             | `(row: TData) => string`                           | —                                  | Accessible action label for clickable rows                                                                           |
| `query`                   | `string`                                           | —                                  | Filters rows to data-column values that contain it                                                                   |
| `height`                  | `number \| string`                                 | —                                  | Max scrollable height                                                                                                |
| `serverSide`              | `ServerSideConfig`                                 | —                                  | Server-side pagination/sorting/filtering (`onQueryChange` for `query`)                                               |
| `emptyState`              | `ReactNode`                                        | —                                  | Empty state content                                                                                                  |
| `header`                  | `boolean`                                          | `true`                             | Show the header row. Hiding it also hides header sorting, resizing, select-all and the actions popovers              |

## Columns

| `kind`        | Fields                                                                                                                                                                                  |
| ------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `"qualifier"` | `content?` (`"checkbox" \| "icon" \| "image"`), `icon?(row)`, `imageSrc?(row)`, `imageAlt?(row)`, `selectLabel?(row)`, `selectDisabledReason?(row)`, `background?`, `avatar?`           |
| `"data"`      | `field` (a key of the row) or `id` + `value(row)`; `title`, `cell?(value, row)`, `sortable?`, `resizable?`, `hideable?`, `sortIcon?`, `weight?`, `minWidth?`, `alignment?`, `truncate?` |
| `"display"`   | `id`, `title?`, `cell(row)`, `width` (`{ weight, minWidth? }` or `{ fixed }`), `hideable?`, `alignment?`, `truncate?`                                                                   |
| `"actions"`   | `cell?(row)`, `rowButtons?`, `showColumnVisibility?`, `showSorting?`, `sortingFooterText?`                                                                                              |

With `"multi-select"` the qualifier holds a checkbox. With `"single-select"`
it holds a radio: the radios of one table form one group, the arrow keys move
the pick, and the picked row shows the selected state. Without a qualifier
column, a single-select row is picked only by a click.

Each `cell` is a render function, not a component: the table calls it on
each render, so a new column array on each render keeps the cells' elements,
focus and state. Call hooks in a component that the cell returns.

`selectDisabledReason` returns why a row cannot be selected, or `null` when
it can. A row with a reason is left out of select-all, and its checkbox is
disabled but stays in the tab order (a radio too). Hovering or focusing its qualifier shows
the reason as a tooltip, and the checkbox reads it as its accessible
description. Give a reason for every row
that cannot be selected, and say what the user can do instead when there is
something.

A `field` column's value is that field; a `value` column's is whatever `value`
returns (a string, number, boolean, null or undefined). Either way the value
drives sorting and `query`.

## Sorting

A sortable data column's header has a sort button named "Sort by" plus the
column title, and the header sets `aria-sort`. Clicks go through the two
orders, then back to the given order. The arrow of the sorted column stays
shown; the arrows of the other columns show on hover. The sort and the column
widths last only while the table is mounted.

## Footer

The footer mode is derived automatically from `selectionBehavior`:

- **Selection footer** (when `selectionBehavior` is `"single-select"` or `"multi-select"`) — shows selection count, optional view/clear buttons, count pagination
- **Summary footer** (when `selectionBehavior` is `"no-select"` or omitted) — shows "Showing X\~Y of Z", list pagination, optional extra element
