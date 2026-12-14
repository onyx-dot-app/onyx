# SearchableTable

**Import:** `import { SearchableTable } from "@opal/components";`

A [`Table`](../table/README.md) with its own header bar, set off by a divider.
The bar starts with a quiet search field. The filters follow it in the same
row, each in its own box. The summary, such as the count of the selected rows,
and the actions take the free space at the end of the bar. So the search field
and the filters do not move when the summary or the actions show. On a narrow
bar, the filters and the end wrap below the search field.

The table does not filter `items` by the search itself. Filter `items` in the
caller, or pass `query` to filter the data columns.

## Props

All [`Table`](../table/README.md) props, and:

| Prop      | Type                    | Default | Description                                                                     |
| --------- | ----------------------- | ------- | ------------------------------------------------------------------------------- |
| `search`  | `SearchableTableSearch` | —       | `value`, `onChange`, `placeholder` (also the label), optional `ref`, `readOnly` |
| `summary` | `ReactNode`             | —       | At the end of the bar, before the actions, such as "3 selected"                 |
| `filters` | `ReactNode`             | —       | After the search field, each in its own 12rem box. Pass several as an array     |
| `actions` | `ReactNode`             | —       | At the end of the bar, after the summary                                        |

## Usage

```tsx
<SearchableTable
  search={{ value: query, onChange: setQuery, placeholder: "Search skills" }}
  filters={[
    <InputSingleSelect key="source" ... />,
    hasGroups && <InputSingleSelect key="group" ... />,
  ]}
  summary={selected.length > 0 && `${selected.length} selected`}
  actions={selected.length > 0 && <BulkMenu />}
  items={visibleRows}
  columns={columns}
  getRowId={(row) => row.id}
/>
```
