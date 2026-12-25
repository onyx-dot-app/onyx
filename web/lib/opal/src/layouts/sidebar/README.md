# SidebarLayouts

**Import:** `import { SidebarLayouts, useSidebarState } from "@opal/layouts";`

Namespaced layout primitives for app sidebars. Provides responsive
positioning (mobile overlay / medium overlay / desktop column), a
scrollable body with scroll-position persistence, and a topbar that
renders a logo + fold toggle.

Fold state is managed by `SidebarStateProvider` (see `@opal/layouts/root`).
All `SidebarLayouts` primitives and any component that calls
`useSidebarState()` must be rendered inside a `SidebarStateProvider`.

## CSS custom properties

The following must be defined by the consuming app:

| Variable                   | Example | Description                         |
| -------------------------- | ------- | ----------------------------------- |
| `--sidebar-width-folded`   | `4rem`  | Width when the sidebar is collapsed |
| `--sidebar-width-expanded` | `15rem` | Width when the sidebar is open      |

Every part of a fold takes the shared `--duration-sidebar-fold` token: the
column width, the mobile overlay and backdrop, and each `SidebarTab` label.

## Components

### `SidebarLayouts.Root`

Sidebar entry point. Handles three viewport sizes:

- **Desktop** — normal flex-row participant; width animates between
  `--sidebar-width-folded` and `--sidebar-width-expanded`.
- **Medium** (`< 912 px`) — fixed overlay; a spacer div preserves the
  folded width in the layout flow. Backdrop closes on click.
- **Mobile** (`< 724 px`) — full-height fixed overlay with a tinted and
  blurred backdrop that closes on click.

| Prop           | Type                             | Default | Description                                            |
| -------------- | -------------------------------- | ------- | ------------------------------------------------------ |
| `foldable`     | `boolean`                        | `false` | Enable fold/unfold (and ⌘⇧S / Ctrl+Shift+S) on desktop |
| `rail`         | `ReactNode`                      | —       | A `SidebarLayouts.Rail` shown before the sidebar       |
| `peek`         | `string \| null`                 | `null`  | The rail tab whose sidebar peeks                       |
| `onPeekChange` | `(peek: string \| null) => void` | —       | Turns peeking on; called with the tab, or `null`       |
| `children`     | `ReactNode`                      | —       | `Header`, `Body`, `Footer`, `Section`, `Divider`       |

With a `rail`, the sidebar always folds, and folding hides it fully while the
rail stays. Folded: the desktop column and the small-screen spacer are as wide
as the rail (`--sidebar-width-folded`); on mobile the rail and the sidebar
slide out together. Tabs in the rail are always folded: icons with label
tooltips. The panel's own contents never fold: the column clips the panel
away whole, so nothing in it fades or hides on its own. Under a rail, `Header` shows the `logo` and the `wordmark` together
with no fold button: the rail holds it.

**Peek.** With `onPeekChange`, a folded sidebar beside the page (desktop and small screens) peeks: hovering a rail
tab wrapped in `SidebarLayouts.RailPeek` calls `onPeekChange(key)`, and the
full panel shows beside the rail, over the page, styled the same as the open sidebar. Render that
tab's content in the panel while `peek` is set. The peek opens after a short
hover, switches when the pointer rests on another tab, and closes when the
pointer leaves the rail and the panel, on Escape, or when the sidebar unfolds.
A peek takes the same blurred backdrop as the open overlay. The pointer passes
through it, so leaving the rail and the panel still closes the peek.

An overlay starts closed when the screen becomes small. The fold state set at full width is kept
meanwhile and comes back when the screen is wide again, whatever the overlay did. One that the user
opened stays open when a page change mounts another `Root`, such as between
the app and the admin panel; a plain click on a panel link closes it.
It stays open while a menu opened from the panel is open. Touch and the
mobile overlay do not peek. Unfolding while peeking docks
the panel: it stays on screen and settles into the column as it widens, and
`peek` stays set until it has settled, so the content does not remount.

On the small-screen and mobile overlays, a plain click on a link in the panel
closes the sidebar; the rail's tabs only switch the panel. Closed, the mobile
overlay is `inert`.

```tsx
const [peek, setPeek] = useState<string | null>(null);
<SidebarLayouts.Root rail={<MyRail />} peek={peek} onPeekChange={setPeek}>
  {(peek ?? currentWindow) === "agents" ? <AgentsContent /> : <ChatContent />}
</SidebarLayouts.Root>;

// In the rail: while peeking is on, the tab shows the peek and no name
// tooltip; open, it keeps the tooltip.
<SidebarLayouts.RailPeek peekKey="agents">
  <SidebarTab icon={SvgBot} href="/agents">
    Agents
  </SidebarTab>
</SidebarLayouts.RailPeek>;
```

A tab that peeks only some of the time (for example, only the tab of the
window shown) keeps the wrapper and sets `disabled`. A different wrapper for
that tab would mount the tab again each time it changes.

### `SidebarLayouts.Rail`

A thin column of window tabs, passed to `Root` as `rail`. Its top corner is
the fold button while the sidebar is open. Folded, the corner shows the `logo`
mark, and hovering or focusing anywhere on the rail (or a peek) shows the open button in its place.
A touch device has no hover, so there the corner is always the open button.
The corner is as tall as the brand row of the sidebar's `Header`, which
publishes its height, so a name or a second line under it moves the rail's
tabs down with the sidebar's.
With no `logo` (for example, a whitelabel `name_only` style), the folded corner
is always the open button too. On a small screen with a `Root` that peeks,
the sidebar cannot stay open beside the page, so the button closes and opens
the peek: it closes a peek (or folds an open overlay), and with nothing open it
opens the peek, which closes when the pointer leaves it or a touch lands outside the sidebar. The rail's
tabs keep their own spacing and do not line up with the sidebar's rows.

| Prop       | Type        | Default | Description                                       |
| ---------- | ----------- | ------- | ------------------------------------------------- |
| `logo`     | `ReactNode` | —       | The logo mark, shown while folded                 |
| `footer`   | `ReactNode` | —       | Bottom items                                      |
| `children` | `ReactNode` | —       | Window tabs: `SidebarTab`s with an icon and label |

### `SidebarLayouts.Header`

Topbar (logo + fold button) with optional pinned content below it
(e.g. a search input or new-session button).

With `logo` and `wordmark`, the fold button is anchored to the row's end and
moves with the column's edge as the sidebar folds, while the wordmark fades in
place. Folded, the button takes the mark's place when the row is hovered or
focused from the keyboard.

| Prop                 | Type                                         | Default | Description                                                                                                                 |
| -------------------- | -------------------------------------------- | ------- | --------------------------------------------------------------------------------------------------------------------------- |
| `renderAppLogo`      | `(folded: boolean) => IconFunctionComponent` | —       | Logo factory; receives the effective fold state (`false` when non-foldable) and returns a component rendered at `size={28}` |
| `logo`               | `ReactNode`                                  | —       | The logo mark, shown in both fold states. With `wordmark`, replaces `renderAppLogo`                                         |
| `wordmark`           | `ReactNode`                                  | —       | The name beside the mark. Fades in place on fold (`--duration-sidebar-wordmark-fade`)                                       |
| `showLogoWhenFolded` | `boolean`                                    | `true`  | When `false`, hides the logo and shows only the fold button when collapsed                                                  |
| `home`               | `{ link: LinkProps; label: string }`         | —       | With `logo` and `wordmark`, under a rail, the brand row links here (e.g. the shown window's home); `label` names the link   |
| `children`           | `ReactNode`                                  | —       | Pinned content below the topbar                                                                                             |

### `SidebarLayouts.Body`

Scrollable content area. Persists scroll position to `sessionStorage`
keyed by `scrollKey` and restores it on pathname changes.

| Prop        | Type        | Default | Description                                                |
| ----------- | ----------- | ------- | ---------------------------------------------------------- |
| `scrollKey` | `string`    | —       | Unique key for scroll persistence (e.g. `"admin-sidebar"`) |
| `children`  | `ReactNode` | —       |                                                            |

### `SidebarLayouts.Footer`

Pinned content below the scroll area (e.g. user avatar, account popover).

### `SidebarLayouts.Section`

Titled group within the scrollable body. Renders a section header with an
optional hover-revealed action. `header` replaces the header row's content
(title, tag, action and `disabled` dimming), for example with a search field
that the action opens in place.

| Prop       | Type                   | Default | Description                                                                                                                                                                                                                                                                                                                                   |
| ---------- | ---------------------- | ------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `title`    | `string \| RichStr`    | —       | Section heading; omit for an untitled spacer                                                                                                                                                                                                                                                                                                  |
| `tag`      | `TagProps`             | —       | Optional tag at the end of the header (e.g. Beta)                                                                                                                                                                                                                                                                                             |
| `action`   | `SidebarSectionAction` | —       | Icon button shown on hover (e.g. a `+` button): `{ icon, "aria-label", onClick, interaction?, ref? }`; the label is also its tooltip. The section draws it at Button size `sm`, the size and inset of a tab's buttons, so the icons line up. Set `interaction: "hover"` while what it opened is open, and it stays visible in its hover state |
| `header`   | `ReactNode`            | —       | Replaces the header's title, tag and action                                                                                                                                                                                                                                                                                                   |
| `disabled` | `boolean`              | —       | Dims the section header to indicate it is unavailable                                                                                                                                                                                                                                                                                         |
| `children` | `ReactNode`            | —       |                                                                                                                                                                                                                                                                                                                                               |

### `SidebarLayouts.Empty`

The body of a section that has no rows: a transparent card with a dashed border, an icon and a
message in `text-02`. Use it for each empty list in a sidebar, so they look the same.

| Prop       | Type                | Default        | Description                                          |
| ---------- | ------------------- | -------------- | ---------------------------------------------------- |
| `icon`     | `IconFunctionComponent` | **(required)** | The icon of what the section lists                |
| `message`  | `string \| RichStr` | **(required)** | How to add the first row, and what shows here then. It can wrap |
| `children` | `ReactNode`         | —              | Optional control below the card, e.g. a retry button |

### `SidebarLayouts.Divider`

Horizontal rule between groups in the sidebar. Takes no props. It has
`0.5rem` padding on all sides.

## Hooks

### `useSidebarState()`

Returns `{ folded, setFolded }`. Must be used within `SidebarStateProvider`.

```ts
import { useSidebarState } from "@opal/layouts";

const { folded, setFolded } = useSidebarState();
```

## Usage

```tsx
import { SidebarLayouts } from "@opal/layouts";
import { renderAppLogo } from "@/lib/app/utils";
import { useShowLogoWhenFolded } from "@/lib/sidebar/hooks";

function MySidebar() {
  const showLogoWhenFolded = useShowLogoWhenFolded();

  return (
    <SidebarLayouts.Root foldable>
      <SidebarLayouts.Header
        renderAppLogo={renderAppLogo}
        showLogoWhenFolded={showLogoWhenFolded}
      >
        <SearchInput />
      </SidebarLayouts.Header>

      <SidebarLayouts.Body scrollKey="my-sidebar">
        <SidebarLayouts.Section title="Recent">
          <NavItems />
        </SidebarLayouts.Section>
      </SidebarLayouts.Body>

      <SidebarLayouts.Footer>
        <UserAvatar />
      </SidebarLayouts.Footer>
    </SidebarLayouts.Root>
  );
}
```
