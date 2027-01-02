# SearchableTable

**Import:** `import { SearchableTable } from "@opal/components";`

A [`Table`](../table/README.md) with its own header bar, set off by a divider.
The bar is a [`Toolbar`](../../layouts/toolbar/README.md): a search field, the
filters in the same row, and the summary, such as the count of the selected
rows, with the actions at the end. The search field has the same border and
height as the filter selects, so the bar reads as one row of inputs. The search field and the filters do not move
when the summary or the actions show.

The table does not filter `items` by the search itself. Filter `items` in the
caller, or pass `query` to filter the data columns.

`search` is optional. With no `search`, `filters`, `summary` or `actions`, the
table shows no bar and no divider.

## Props

All [`Table`](../table/README.md) props, and:

| Prop      | Type                    | Default | Description                                                                                                            |
| --------- | ----------------------- | ------- | ---------------------------------------------------------------------------------------------------------------------- |
| `search`  | `SearchableTableSearch` | —       | `value`, `onChange`, `placeholder` (also the label), optional `ref`, `readOnly`. Left out, the bar has no search field |
| `summary` | `ReactNode`             | —       | At the end of the bar, before the actions, such as "3 selected"                                                        |
| `filters` | `ReactNode[]`           | —       | After the search field, each in its own 12rem box                                                                      |
| `actions` | `ReactNode`             | —       | At the end of the bar, after the summary                                                                               |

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

A list with no bar:

```tsx
<SearchableTable items={versions} columns={columns} getRowId={(row) => row.id} />
```
