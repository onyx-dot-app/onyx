# Animations

Components that paint nothing of their own and only animate the content that they wrap.

| Component                 | Role                                                      |
| ------------------------- | --------------------------------------------------------- |
| [Presence](./presence/)   | Animates content in when it appears and out when it goes  |
| [Hoverable](./hoverable/) | Shows content while the pointer is on its group           |
| [Fold](./fold/)           | Opens and closes the height of content, as an accordion   |

A component that draws something and moves it (a loader, `CometEdge`) does not belong here. A
component with its own frame (`Modal`, `Dropdown`) keeps its animation in its own stylesheet.
