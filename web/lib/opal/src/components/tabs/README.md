# Tabs

Compound tab navigation component built on Radix UI Tabs. Three visual variants, animated pill indicator, optional scroll arrows, and right-side slot.

## Usage

```tsx
import { Tabs } from "@opal/components";

<Tabs defaultValue="overview">
  <Tabs.List>
    <Tabs.Trigger value="overview">Overview</Tabs.Trigger>
    <Tabs.Trigger value="details">Details</Tabs.Trigger>
  </Tabs.List>
  <Tabs.Content value="overview">Overview content</Tabs.Content>
  <Tabs.Content value="details">Details content</Tabs.Content>
</Tabs>;
```

## Variants

### Contained (default)

Equal-width tabs, at least 2.25rem tall, laid out in a grid on a tinted background. The active tab sits on a white card with a subtle shadow, which slides to the next tab when the selection changes. Best for primary page-level navigation.

```tsx
<Tabs variant="contained">
  <Tabs.List>
    <Tabs.Trigger value="a">Tab A</Tabs.Trigger>
    <Tabs.Trigger value="b">Tab B</Tabs.Trigger>
  </Tabs.List>
</Tabs>
```

### Pill

Content-width tabs, at least 1.75rem tall. The active tab's filled background and the underline indicator both slide between tabs. Good for secondary navigation or filter-style tabs.

```tsx
<Tabs variant="pill">
  <Tabs.List>
    <Tabs.Trigger value="all">All</Tabs.Trigger>
    <Tabs.Trigger value="active">Active</Tabs.Trigger>
  </Tabs.List>
</Tabs>
```

### Underline

Like pill, but 2.25rem tall with the indicator over the bottom of the tabs, and without the filled active background — only the underline indicator is shown, and it slides between tabs.

```tsx
<Tabs variant="underline">
  <Tabs.List>
    <Tabs.Trigger value="cloud">Cloud-based</Tabs.Trigger>
    <Tabs.Trigger value="self">Self-hosted</Tabs.Trigger>
  </Tabs.List>
</Tabs>
```

### Animation

The active state slides from the old tab to the new one: in `contained` the white card, in `pill` both the filled background and the underline bar, in `underline` the bar. It moves with a `transform`, and slides only when the selection changes. Any other move snaps into place: the first placement, the first placement after the tabs were hidden (for example in an inactive panel), a resize, a layout shift from an animating ancestor, and a scroll. The slide turns off for reduced motion. The indicators carry `data-animate` while a slide can run. Panels (`Tabs.Content`) swap without animation.

Every label renders as an Opal `Content` with `color="interactive"`: each tab is an interactive surface whose state sets `--interactive-foreground` and `--interactive-foreground-icon`, so title and icon colours fade with the slide. Contained labels use the `main-ui` size (16px icon); pill and underline use `secondary` (12px icon).

## Features

### Icons and Tooltips

```tsx
<Tabs.Trigger value="settings" icon={SvgSettings} tooltip="Manage settings">
  Settings
</Tabs.Trigger>
```

### Disabled trigger with tooltip

```tsx
<Tabs.Trigger value="premium" disabled tooltip="Upgrade to unlock">
  Premium
</Tabs.Trigger>
```

### Right-side content

```tsx
<Tabs variant="pill">
  <Tabs.List rightChildren={<Button size="sm">Add New</Button>}>
    <Tabs.Trigger value="all">All</Tabs.Trigger>
    <Tabs.Trigger value="mine">Mine</Tabs.Trigger>
  </Tabs.List>
</Tabs>
```

### Horizontal scroll arrows

When tabs overflow the available width, show navigation arrows:

```tsx
<Tabs variant="pill">
  <Tabs.List enableScrollArrows>
    {manyTabs.map((t) => (
      <Tabs.Trigger key={t.value} value={t.value}>
        {t.label}
      </Tabs.Trigger>
    ))}
  </Tabs.List>
</Tabs>
```

### Controlled mode

```tsx
<Tabs value={activeTab} onValueChange={setActiveTab}>
  …
</Tabs>
```

### Space below the tab list

```tsx
<Tabs value={activeTab} onValueChange={setActiveTab} gap={4}>
  …
</Tabs>
```

`gap` puts that spacing step (`N / 4` rem) between the list and the panel.
Unset, the panel sits flush against the list.

### Content padding

```tsx
<Tabs.Content value="tab" padding={2}>
  Padded content
</Tabs.Content>
```

## Props

### `Tabs` (Root)

Forwards all [Radix Tabs.Root](https://www.radix-ui.com/docs/primitives/components/tabs) props except `className` / `style`.

| Prop            | Type                                   | Default       | Description                            |
| --------------- | -------------------------------------- | ------------- | -------------------------------------- |
| `variant`       | `"contained" \| "pill" \| "underline"` | `"contained"` | Visual variant for the whole tab group |
| `gap`           | `Spacing`                              | —             | Space between the tab list and the panel (`N / 4` rem); unset, flush |
| `defaultValue`  | `string`                               | —             | Initially active tab (uncontrolled)                                  |
| `value`         | `string`                               | —             | Controlled active tab                                                |
| `onValueChange` | `(value: string) => void`              | —             | Called when active tab changes                                       |
| `activationMode` | `"manual" \| "automatic"`             | `"manual"`    | Manual: arrows move focus, Enter or Space selects. Automatic: arrows select |
| `fill`          | `boolean`                              | `false`       | In a column that gives it height (a `SettingsLayouts.Root` with `fill`), take the free height and give it to the active panel, a flex column, so a child with `grow` fits the window |

### `Tabs.List`

| Prop                 | Type        | Default | Description                                          |
| -------------------- | ----------- | ------- | ---------------------------------------------------- |
| `rightChildren`      | `ReactNode` | —       | Content pinned to the right (pill/underline only)    |
| `enableScrollArrows` | `boolean`   | `false` | Show scroll arrows on overflow (pill/underline only) |

### `Tabs.Trigger`

| Prop          | Type                                     | Default      | Description                            |
| ------------- | ---------------------------------------- | ------------ | -------------------------------------- |
| `value`       | `string`                                 | **required** | Tab value                              |
| `children`    | `string \| RichStr`                      | **required** | The label; always rendered as `Content` |
| `description` | `string \| RichStr`                      | —            | Smaller text below the label; contained tabs only, other variants ignore it |
| `icon`        | `FunctionComponent<IconProps>`           | —            | Icon before the label                  |
| `tooltip`     | `string`                                 | —            | Tooltip on hover                       |
| `tooltipSide` | `"top" \| "bottom" \| "start" \| "end"` | `"top"`      | Tooltip placement; `start`/`end` follow the text direction |
| `disabled`    | `boolean`                                | —            | Disables the tab (tooltip still shows) |
| `isLoading`   | `boolean`                                | —            | Shows a spinner after the label        |
| `marker`      | `string`                                 | —            | Blue dot after the label, e.g. for something that waits on a person; the text is its accessible name |

### `Tabs.Content`

| Prop          | Type      | Default      | Description                                                                            |
| ------------- | --------- | ------------ | -------------------------------------------------------------------------------------- |
| `value`       | `string`  | **required** | Must match a `Tabs.Trigger` value                                                      |
| `padding`     | `Spacing` | `0`          | Additional inner padding, as a spacing step (`N / 4` rem)                              |
| `keepMounted` | `boolean` | `false`      | Keeps the panel mounted but hidden while inactive, so form state survives a tab switch |
