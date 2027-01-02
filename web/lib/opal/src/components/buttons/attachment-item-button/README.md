# AttachmentItemButton

**Import:** `import { AttachmentItemButton, type AttachmentItemButtonProps } from "@opal/components";`

A row for a file-like resource: a large tinted tile (icon or image) beside a
title/description, an expanding center slot, and a reserved trailing action
slot. The tile's rounding (`--radius-08`) complements the row's container
rounding (`--radius-12`).

## Structure

```
root                      Surface + Container
├─ title                  tile + icon-less Content (main-ui / section, frozen)
│   ├─ tile               icon on tint, or image cover-filling; InputCheckbox when selected
│   └─ Content            title, description, optional inline editing
├─ center                 centerChildren — flex-1, caller-aligned
└─ action                 rightChildren — min-width --spacing-block-36, always reserved
```

## Tile

Exactly one of two arms, enforced at the type level:

- `icon` — centered on the tinted tile.
- `imageSrc` + `imageAlt` — image fills the tile (`object-fit: cover`).
  `imageAlt` is mandatory: the image is content, not chrome.

When `state="selected"`, the tile swaps its content for a checked `InputCheckbox`.

## Interactivity

A row that reacts to hover is a row that a click acts on:

- **Button** — pass `onClick`. A focusable `role="button"` div with
  native-style Enter/Space activation. Not a `<button>`, so action buttons in
  `rightChildren` never nest invalid HTML. Clicks and keystrokes from nested
  interactive children never activate the row — no `stopPropagation` needed
  at call sites.
- **Anchor** — pass `href` (+ `target`).
- **Passive** — pass neither. The row has no hover, focus or pressed state,
  no button role and no tab stop. The buttons in `rightChildren` stay active.
  This is the rule of `Surface` for every surface with no action.

`prominence` sets the intensity at rest: `"primary"` rests on
`background-tint-00`, `"secondary"` on `background-tint-01`, and
`"tertiary"` (default) is transparent. Hover / selected / disabled palettes
come from `Surface` and are shared across all three.

## Variant

- `"default"` (default) — a row that can be selected. It is `Surface`'s
  `select-heavy`, and it takes `state`.
- `"danger"` — a row for an item that failed. It is `Surface`'s `danger`: the
  title and the icon take the danger colour, on the background that
  `prominence` gives. It takes no `state`, because the `danger` surface has no
  selected look. Give it `border="solid" borderColor="error"` for a border of
  the same meaning.

```tsx
<AttachmentItemButton
  variant="danger"
  prominence="secondary"
  border="solid"
  borderColor="error"
  icon={SvgX}
  title="Report generation failed"
  description="Generate a new report to try again."
/>
```

`border` (`"none"` by default, `"solid"` or `"dashed"`) draws a 1px border inside
the row. The padding gives up that 1px, so the tile keeps its place and a
bordered row is 44px tall, the same as one without a border. `borderColor` gives
the border a status colour, for example `"error"` for a file that failed.

## Content

The `Content` axis is frozen at `main-ui`/`section` — the tile is this
component's identity, so `sizePreset`/`variant` are not exposed. `title` and
`description` default to one line each (`titleMaxLines` /
`descriptionMaxLines` widen this). `editable` + `onTitleChange` enable
Content's inline title editing.

## Loading

`loading` is for a row whose item has not loaded, such as a file that the
server still builds. Two shimmering lines stand in for the title and the
description, which do not show, so `title` is not given. The tile and
`rightChildren` show as usual.

## Gap

`gap` adds space between the title and `centerChildren`, in `Spacing` steps
(`N / 4` rem), on top of the row's own gap. It defaults to 0.

## Usage

```tsx
// File row: click-selectable, hover-revealed delete
<AttachmentItemButton
  icon={SvgFileText}
  title={file.name}
  description="PDF"
  state={selected ? "selected" : "empty"}
  onClick={toggle}
  centerChildren={<Text font="secondary-body" color="text-03">2 days ago</Text>}
  rightChildren={<Button icon={SvgTrash} onClick={remove} prominence="tertiary" size="sm" />}
/>

// Token row on a page surface: a click opens the revoke confirmation
<AttachmentItemButton
  prominence="secondary"
  onClick={confirmRevoke}
  icon={SvgKey}
  title={token.name}
  description={token.display}
  rightChildren={<Button icon={SvgTrash} onClick={revoke} prominence="tertiary" size="sm" />}
/>
```
