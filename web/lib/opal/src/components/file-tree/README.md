# FileTree

**Import:** `import { FileTree, type FileTreeProps } from "@opal/components";`

Files grouped by folder, as an ARIA tree. Each level lists its folders, then its files, each
sorted by name. A `pinned` top-level file, such as an entry file, comes first, above the folders. A folder opens and closes on click. Use it for a list of files beside a viewer of
the selected file, such as the aside of a `SplitCard`.

- A tree with 10 files or fewer starts with every folder open. A larger tree starts with only the
  folders of the selected file open.
- When the selection changes, from the tree or from elsewhere such as a link, the selected file's
  folders open.
- The keyboard follows the tree pattern: Up and Down move between the shown items, Home and End go
  to the first and last item, Right opens a folder and then moves into it, Left closes a folder or
  moves to its parent, and Enter or Space opens a file or toggles a folder. Left and Right swap in
  a right-to-left page. The tree is one Tab stop.

## Props

| Prop         | Type                     | Default | Description                                   |
| ------------ | ------------------------ | ------- | --------------------------------------------- |
| `paths`      | `readonly string[]`      | —       | Every file by its full path; `/` separates folders |
| `selected`   | `string \| undefined`    | —       | The selected file's path                      |
| `onSelect`   | `(path: string) => void` | —       | Called with a file's path when the user opens it |
| `pinned`     | `string`                 | —       | A top-level file listed first, such as `SKILL.md`; a file of that name in a folder keeps its place |
| `describe`   | `(path: string) => string \| RichStr \| undefined` | — | A line under a file's name, such as how a version changes it |
| `aria-label` | `string`                 | —       | The tree's accessible name                    |

## Usage

```tsx
<SplitCard
  aside={
    <FileTree
      aria-label="Files"
      paths={files.map((file) => file.path)}
      selected={selected}
      onSelect={setSelected}
    />
  }
>
  <FileViewer path={selected} />
</SplitCard>
```
