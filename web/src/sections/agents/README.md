# `sections/agents/`

Agent UI shared by several agent pages (admin agents table, agents catalog,
agent page, etc.) that is not a component of its own: hooks such as the
admin menus and bulk actions. Agent components, `AgentCard` among them, live
in `@/lib/agents/components`.

---

## Admin → Agents

- `AdminAgentsTable`: the admin table of agents on the shared `AdminTable`,
  with owner, group and access filters, search, multi-select, bulk actions and
  drag reorder.
- `useAgentBulkActions`: the bulk toolbar menu (Availability, Edit sharing,
  Delete), the failure report and the dialogs. It plugs the agents' bulk
  endpoint into the shared `useBulkActions` and `useBulkSelection`, as
  `usePluginBulkActions` does for skills and plugins.
- `useAdminAgentMenu`: the admin actions of one agent (open, edit, share, list
  or unlist, stats, delete), for its row's "…" menu and its admin page.
