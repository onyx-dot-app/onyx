# SearchableTable

**Import:** `import { SearchableTable } from "@opal/components";`

A [`Table`](../table/README.md) with its own header bar, set off by a divider.
A quiet search field starts the bar and fills it. A summary, such as the count
of the selected rows, then the filters and the actions are at the end. The
search field does not move when the summary shows.

The table does not filter `items` by the search itself. Filter `items` in the
caller, or pass `query` to filter the data columns.

## Props

All [`Table`](../table/README.md) props, and:

| Prop      | Type                    | Default | Description                                                                     |
| --------- | ----------------------- | ------- | ------------------------------------------------------------------------------- |
| `search`  | `SearchableTableSearch` | —       | `value`, `onChange`, `placeholder` (also the label), optional `ref`, `readOnly` |
| `summary` | `ReactNode`             | —       | After the search field, such as "3 selected"                                    |
| `filters` | `ReactNode`             | —       | After the summary, in a 12rem box, such as a select                             |
| `actions` | `ReactNode`             | —       | At the end of the bar, after the search                                         |

## Usage

```tsx
<SearchableTable
  search={{ value: query, onChange: setQuery, placeholder: "Search skills" }}
  filters={<InputSingleSelect ... />}
  actions={selected.length > 0 && <BulkMenu />}
  items={visibleRows}
  columns={columns}
  getRowId={(row) => row.id}
/>
```
