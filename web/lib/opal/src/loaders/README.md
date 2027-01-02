# Loaders

**Import:** `import { PageLoader, BlockLoader, CardLoader, ChatInputLoader, ChatMessageLoader, DropdownLoader, LineLoader, SidebarLoader, TextLoader, IconLoader } from "@opal/loaders";`

| Loader              | Use it for                                                                                                                                      |
| ------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------- |
| `PageLoader`        | A page or route that is loading: the Onyx mark with a label, centered.                                                                          |
| `BlockLoader`       | Content of unknown shape that has not loaded, such as a drawing: one shimmering block, 120px tall, with a card's rounding.                     |
| `CardLoader`        | A card that has not loaded: a bordered card with a shimmering icon, title and description.                                                      |
| `ChatInputLoader`   | A chat input that has not loaded: one shimmering block with the input bar's height and rounding.                                               |
| `ChatMessageLoader` | A chat message that has not loaded: shimmering lines shaped like a user message (a bubble, at the inline end) or a reply (at the inline start). |
| `DropdownLoader`    | A select or combo box that has not loaded: the input's chrome with a shimmering icon and label.                                                 |
| `LineLoader`        | Lines of text that have not loaded: shimmering rectangles.                                                                                      |
| `SidebarLoader`     | Sidebar tabs that have not loaded: shimmering labels in a tab's footprint, or icons when folded.                                                |
| `TextLoader`        | Real text for a status still in progress: the text itself shimmers.                                                                             |
| `IconLoader`        | An inline spinner, e.g. beside a label or in a row.                                                                                             |

`LineLoader`, `BlockLoader`, `CardLoader`, `ChatInputLoader`, `DropdownLoader` and `TextLoader` share one wave: 40% of the length but at least 40px, a 2s crossing whatever the length, then a 1s pause. Only the colours differ. The shimmer and the spinner hold still under reduced motion (the OS setting or `data-motion="reduced"`). `BlockLoader`, `CardLoader`, `ChatInputLoader`, `DropdownLoader`, `LineLoader`, `SidebarLoader` and `IconLoader` announce themselves to screen readers with the Opal loading label; `TextLoader` shows real text, so it says nothing extra.

## BlockLoader

```tsx
<BlockLoader label={t("drawing")} />
```

Props: `label` (default: the Opal loading label). One shimmering block, 120px tall, with `rounding={12}`, marked `aria-busy`. The content replaces it in place. It fills its column.

## CardLoader

```tsx
<CardLoader />
<CardLoader descriptionLines={2} />
<CardLoader border="dashed" rounding={3} color="background-tint-00" />
```

Props: `descriptionLines` (default `1`), plus the plain-mode `Card` props it forwards (`padding`, `rounding`, `color`, `border`, `borderColor`, `shadow`, `disabled`, `ref`, `data-*`). `children` and `expandable` are not accepted: the loader fills the body and is never expandable. Unset, the card is transparent and solid-bordered, with `rounding={4}` and `padding={4}`. The inside imitates a `ContentAction` row; it is not a `Content`.

## ChatInputLoader

```tsx
<ChatInputLoader />                  // the chat input: text row and controls row
<ChatInputLoader controls={false} /> // the search input: text row only
```

Props: `controls` (default `true`). One shimmering block as tall and as round as the input bar at rest: 88px with the controls row, 44px without it. The input replaces it without a shift. It fills its column.

## ChatMessageLoader

```tsx
<ChatMessageLoader orientation="end" />    // the user's message: a bubble
<ChatMessageLoader orientation="start" />  // the reply: plain lines
```

Props:

- `orientation` (`"start" | "end"`, default `"start"`), on the inline sides, so it mirrors in right-to-left text. `"end"` is a bubble shaped and tinted like a user message (`tint-02`); its bars are a step darker (`tint-03`) so they stay visible on it. `"start"` is plain lines.
- `lines`: lines of text, at least 1. Unset, a random count: 1 to 3 for `"end"`, 1 to 5 for `"start"`.
- `lastLineWidth`: the last line's width, as on `LineLoader`. Unset, a random width.
- `bubbleWidth` (`"end"` only): the bubble's share of the column, `"1/3" | "1/2" | "2/3"`. Unset, a random width.

The random shape is seeded from the instance's `useId`, so each loader has its own shape, the same on the server and the client and on every render. Stack several, alternating, to stand in for a conversation. Each loader is hidden from assistive technology (`aria-hidden`), so a stack does not announce "loading" once per line; give the stack one `role="status"` with a label.

## DropdownLoader

```tsx
<DropdownLoader />
```

No props. The input's resting chrome (border, background, radius, padding) holding a shimmering icon and label and a static chevron icon, laid out like a select's trigger, so it is as tall as the input; it fills its column, so in an `InputHorizontal` give the row `fillInput`.

## LineLoader

```tsx
<LineLoader />
<LineLoader lines={3} width="2/3" />
```

Props: `lines` (default `1`), `width` of the last line (`"full" | "3/4" | "2/3" | "1/2" | "1/3" | "1/4"`, default `"full"`), `height` of each line as a `LineHeight` step (`3 | 4 | 5 | 6 | 7 | 8 | 9 | 12`, default `5`, 20px). Each bar keeps its own height and sits centred in its line, so the loader is as tall as what it replaces: `height={9}` (36px) stands in for a select.

## SidebarLoader

```tsx
<SidebarLoader count={3} />        // three tabs, e.g. a section that is loading
<SidebarLoader width="full" />     // one tab with a full-width label
<SidebarLoader folded />           // the folded sidebar's icon-only tab
```

Props:

- `count` (default `1`): the number of tabs.
- `width`: every tab's label width, as on `LineLoader`. Unset, each tab picks a random width (`1/2`, `2/3` or `3/4`), seeded from the instance's `useId` as in `ChatMessageLoader`, so a stack reads as a list.
- `folded` (default `false`): a shimmering 16px icon in place of each label.

Each tab has a sidebar tab's footprint, so the real tabs replace it without a shift. Its bars are a step darker (`tint-03`) than other shimmers, so they stay visible on the sidebar's `tint-02`. The stack announces itself once, with the Opal loading label; the tabs inside are hidden from assistive technology.

## TextLoader

```tsx
<TextLoader>Thinking…</TextLoader>
<TextLoader font="main-ui-body">Indexing documents…</TextLoader>
<TextLoader color="info">Waiting for your approval</TextLoader>
```

Props: `children` (`string | RichStr`; markdown renders inline only, and a code span keeps its chip with `text-02` text instead of the wave), `font` (`TextFont`, default `"main-ui-action"`), `truncate` (default `false`: keep the text on one line, cut with an ellipsis that shimmers with it), `color` (`"default" | "info"`, default `"default"`). The text rests at `text-02` and the wave peaks at `text-04`. `color="info"` shimmers in the info blue instead (`status-info-05` over a lighter blue), e.g. for the item in focus.

The wave is 40% of the text's length, never narrower than 40px. Its rate scales with the length, so it crosses any text in 2s, with a 1s pause between waves; on wrapped text it runs along each line in reading order. Those four values are constants at the top of `text-loader/components.tsx`.

## IconLoader

The static `SvgLoader` ring (a 3/4 circle in `currentColor`), spun, at 16px by default. It takes the same props as any icon, so use it two ways:

```tsx
<IconLoader />                                   // on its own, 16px
<IconLoader size={24} className="text-text-03" />
<Button icon={isSaving ? IconLoader : SvgCheck}>Save</Button> // the Button sets the size
```

Colour follows `currentColor`. There is no separate spinning icon: `SvgLoader` is static and unsized, and `IconLoader` is what spins and sizes it.

## PageLoader

See `page-loader/README.md`.
