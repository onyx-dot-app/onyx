# SplitCard

**Import:** `import { SplitCard, type SplitCardProps } from "@opal/layouts";`

A bordered card in two panes: a narrow aside (10rem) beside a main pane that takes the rest. On small
screens the aside sits above the main pane, at most 10rem high and scrollable. Use it for a list beside a viewer of the selected item, such as the files of a skill.

## Props

| Prop        | Type        | Default | Description                                  |
| ----------- | ----------- | ------- | -------------------------------------------- |
| `aside`     | `ReactNode` | —       | The narrow pane at the start; without it, only the main pane shows |
| `children`  | `ReactNode` | —       | The main pane                                |
| `minHeight` | `number`    | —       | Minimum height of the card, in rem           |
| `fill`      | `boolean`   | `false` | Fill the parent's height; each pane scrolls  |
| `grow`      | `boolean`   | `false` | Take the free height of a flex column, at least `minHeight`; each pane scrolls |
| `resizable` | `boolean`   | `false` | Drag the divider (or focus it and use the arrow keys) to resize the aside, between 8rem and the card width less 16rem; double-click resets it |
| `resizeLabel` | `string`  | —       | The divider's accessible name                |

## Usage

```tsx
<SplitCard minHeight={32} aside={<FileList />}>
  <FileViewer />
</SplitCard>
```
