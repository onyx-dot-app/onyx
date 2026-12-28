# DiagramPanel

**Import:** `import { DiagramPanel } from "@opal/components";`

A card for a diagram, such as a rendered Mermaid chart. It is the sibling of
a `muted` [`CodePanel`](../code-panel/README.md): `CodePanel` shows text, and
`DiagramPanel` shows content that is drawn. The two have the same card and the
same top bar.

| Part                  | Use                                                                           |
| --------------------- | ----------------------------------------------------------------------------- |
| `DiagramPanel.Header` | The title row: an icon, a title, controls, and a copy button                  |
| `DiagramPanel.View`   | The diagram on the panel's well. A wide diagram scrolls sideways under a fade |

The panel is a muted `CodePanel` card, so a block that shows a diagram and
then its source keeps one panel: put a `CodePanel` part, such as
`CodePanel.Content`, or a code well in the place of the `View`.

## Props

### `DiagramPanel.Header`

The props of `CodePanel.Header`: `title`, `icon`, `rightChildren` and
`copyText`. A control in `rightChildren` is a `Button` with `size="md"` and
`prominence="internal"`, as the copy button is.

### `DiagramPanel.View`

| Prop          | Type        | Default | Description                                                                           |
| ------------- | ----------- | ------- | ------------------------------------------------------------------------------------- |
| `children`    | `ReactNode` | —       | The diagram, or a loader while `pending`                                              |
| `scrollLabel` | `string`    | —       | Names the view while a wide diagram scrolls, e.g. "Scrollable diagram"                |
| `pending`     | `boolean`   | `false` | The diagram is not ready: the children sit in the centre of the view                  |
| `minHeight`   | `string`    | —       | A CSS length, e.g. to hold a pending view near the height that the diagram will have  |

## Layout

The view is an 8px well with 16px of padding, on `background-tint-01`. A
diagram that is drawn on another colour sets `--opal-diagram-panel-surface` on
the view to that colour, so the well and the diagram are one surface.

A diagram wider than the well scrolls sideways. Its end edge fades out until
the scroll reaches the end. While it scrolls, the view is a keyboard stop, and
the Left and Right arrow keys scroll it.

## Usage

```tsx
<DiagramPanel>
  <DiagramPanel.Header
    title="mermaid"
    icon={SvgCode}
    copyText={source}
    rightChildren={
      <Button icon={SvgMaximize2} size="md" prominence="internal" aria-label="Expand" onClick={expand} />
    }
  />
  <DiagramPanel.View scrollLabel="Scrollable diagram">
    <MyDiagram />
  </DiagramPanel.View>
</DiagramPanel>
```
