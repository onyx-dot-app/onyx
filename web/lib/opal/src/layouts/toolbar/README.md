# Toolbar

**Import:** `import { Toolbar, type ToolbarProps } from "@opal/layouts";`

A row of a search field, filters, and a summary with actions above a list or table. The search field
starts the row. Each filter follows in its own 12rem box. The summary, such as the count of the selected
rows, and the actions take the free space at the end of the row. So the search field and the filters do
not move when the summary or the actions show. On a narrow page the items wrap to new lines.

## Props

| Prop      | Type          | Default | Description                                                                                       |
| --------- | ------------- | ------- | ------------------------------------------------------------------------------------------------- |
| `search`  | `ReactNode`   | —       | The search field, usually `InputTypeIn` with `icon="search"`. Left out, the filters start the row |
| `filters` | `ReactNode[]` | `[]`    | Filter inputs after the search field, such as `InputSingleSelect`                                 |
| `summary` | `ReactNode`   | —       | At the end of the row, before the actions, such as "3 selected"                                   |
| `actions` | `ReactNode`   | —       | Controls at the end of the row, such as bulk actions                                              |

## Usage

```tsx
<Toolbar
  search={<InputTypeIn icon="search" value={query} onChange={…} />}
  filters={[
    <InputSingleSelect key="type" … />,
    hasGroups && <InputSingleSelect key="group" … />,
  ]}
  summary={selected > 0 && `${selected} selected`}
  actions={selected > 0 && <Button>Share</Button>}
/>
```
