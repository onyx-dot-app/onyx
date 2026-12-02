# TagList

**Import:** `import { TagList, type TagListProps } from "@opal/layouts";`

Wrap-flowing row of `Tag`s outside an input, for any labelled list. Use it instead of hand-mapping `Tag`s at call sites.

## Props

| Prop           | Type                    | Default        | Description                                                                                                           |
| -------------- | ----------------------- | -------------- | --------------------------------------------------------------------------------------------------------------------- |
| `items`        | `TagListItem[]`         | **(required)** | `{ id, label, icon?, error?, details? }`: the item type `InputTypeInTag` uses, with `details`. With `onRemove`, items have no `details` |
| `onRemove`     | `(id: string) => void`  | —              | Renders a remove button on every item tag. Omit for passive tags and for items with `details` |
| `maxVisible`   | `number`                | —              | Collapse items beyond this count into a "+N" tag whose tooltip names the hidden entries. A click on it shows them all |
| `overflowIcon` | `IconFunctionComponent` | —              | Icon on the "+N" overflow tag                                                                                         |

## Usage

```tsx
<TagList
  items={tags}
  onRemove={(id) => setTags(tags.filter((t) => t.id !== id))}
  maxVisible={5}
/>
```

An item with `details` is a button tag that opens its details in a popover, by click, tap or keyboard. The type does not allow `details` together with `onRemove`.

```tsx
<TagList
  items={apps.map((app) => ({
    id: app.id,
    label: app.name,
    icon: app.logo,
    details: <AppSummary app={app} />,
  }))}
  maxVisible={6}
/>
```

Tags render truncated (`truncate`), so a long label ends in an ellipsis and shows in full on hover. There is no Figma component for a standalone tag row. Sizing and spacing follow the `Input/Tags` tag row.
