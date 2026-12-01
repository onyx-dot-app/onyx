/**
 * Every app-wide chat shortcut, in `useHotkey` syntax. `toggleSidebar` is
 * bound by Opal's `SidebarLayouts.Root`, and `find` by `ChatFind` while a chat
 * is shown; they are listed here so the shortcut list stays complete.
 * ⌘E is not used: Chrome takes it on some setups (the extension side panel).
 */
export const CHAT_SHORTCUTS = {
  commandPalette: "mod+k",
  newChat: "mod+shift+o",
  toggleSidebar: "mod+shift+s",
  toggleOutputPanel: "mod+shift+e",
  openModelPicker: "mod+/",
  previousChat: "alt+ArrowUp",
  nextChat: "alt+ArrowDown",
  find: "mod+f",
} as const;

/** ⌘⌥1–9 on macOS, Ctrl+Alt+1–9 elsewhere: ⌘1–9 and Alt+1–9 switch browser tabs. */
export const JUMP_TO_CHAT_SHORTCUTS: readonly string[] = Array.from(
  { length: 9 },
  (_, index) => `mod+alt+${index + 1}`
);
