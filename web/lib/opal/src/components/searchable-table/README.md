# SearchableTable

**Import:** `import { SearchableTable } from "@opal/components";`

A [`Table`](../table/README.md) with its own header bar, set off by a divider.
The bar starts with a box for a summary, such as the count of the selected
rows. A quiet search field follows the box and fills the bar. The filters and
the actions are at the end. The box keeps its width when the summary is empty,
so the search field does not move when the summary shows.

The table does not filter `items` by the search itself. Filter `items` in the
caller, or pass `query` to filter the data columns.

## Props

All [`Table`](../table/README.md) props, and:

| Prop      | Type                    | Default | Description                                                                     |
| --------- | ----------------------- | ------- | ------------------------------------------------------------------------------- |
| `search`  | `SearchableTableSearch` | —       | `value`, `onChange`, `placeholder` (also the label), optional `ref`, `readOnly` |
| `summary` | `ReactNode`             | —       | At the start of the bar, in a box of 6rem or more, such as "3 selected"         |
| `filters` | `ReactNode`             | —       | After the search field, in a 12rem box, such as a select                        |
| `actions` | `ReactNode`             | —       | At the end of the bar, after the filters                                        |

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
