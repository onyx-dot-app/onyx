# Plugins

> The admin and member surfaces for MCP servers and API apps (OpenAPI and
> GraphQL), and the rules that decide whether a plugin is on in Default Chat.

**Verified against:** `a4e97fcea1` (2026-10-29)
**Edition:** CE.
Group or user restriction needs EE.

---

## User experience

- **An admin** opens the Agents & Plugins sidebar section. Admin >
  Integrations (`/admin/integrations`, the same `CustomizeLayout` header as
  Customize, with the kind filter All, MCP servers, Apps) has one table: the integrations from
  `GET /admin/integrations`, then each catalog entry that the user can set up
  (`GET /integrations/catalog`, `can_set_up`; a scoped action manager sees
  them too), as a row with Needs setup, unless an integration from the entry
  is shared (state not `off`); Browse the directory sets an entry up again. Name (the setup
  reason when `setup_reason` is set, else the description) with
  the type chip (`sections/integrations/integrationLabels.ts:useKindBadge`),
  Access and the row menu (`sections/integrations/IntegrationAdminMenu.tsx`:
  View details, Delete; the delete and its confirmation come from
  `lib/integrations/hooks.tsx:useIntegrationDelete`, also the detail pages'
  header trash; the
  name is edited in place in the page title, and the description on the Overview, when `can_manage`) (ten to a page through `sections/customize/AdminTable.tsx`, the
  same `SearchableTable` as Admin Skills and Plugins: the search at the start
  of the bar above the rows, the selected count at its end, and the `AdminBulkMenu`
  "…" with Delete, which calls `DELETE /admin/integrations/{id}` per
  selected row; the "…" shows only with a selection, which a search or filter
  keeps for the rows that stay visible), and a row the admin cannot delete has a disabled checkbox
  whose tooltip says why; rows use `AdminNameCell`, and an integration with
  no brand logo gets its type icon tinted by
  `sections/customize/skillIcon.tsx:stableTint`). The Access cell is one
  control: Needs setup (a button, no badge) while the server reports a
  `AdminIntegration.setup_reason` or for a catalog entry, which opens the
  Configuration tab or the entry's setup page; for a user who cannot set it up,
  the Needs setup badge; else the access select of `AdminIntegration.state`
  (`sections/integrations/IntegrationAccessSetting.tsx`: Restricted (the
  state `off`), Available or Required; a global action manager changes it through
  `PUT /admin/integrations/{id}/availability`). Each row's access or setup
  state is computed once, as `Row.state`; the Access column shows it and sorts
  by its label. The default order applies to the
  integrations and puts the rows that need setup first; the catalog entry
  rows follow the integrations. The Name and Access headers sort their column
  (opal `Table`: a sort button named "Sort by <column>", `aria-sort` on the
  header, the arrow of the sorted column always shown; ascending, descending,
  then the default order), the actions header has the sorting menu, and Name
  resizes against Access. Neither the sort nor the widths are saved. Integrations are deleted with
  Delete. The bulk "…" menu has Access (Restricted (`off`), Available,
  Required) for an organization-wide action manager, one
  `PUT .../availability` per selected integration with no group or user
  change, off while a selected integration needs setup, and Delete. The requested servers view `sections/integrations/RequestedIntegrations.tsx`
  lists `GET /admin/integrations/requested`, from
  `integrations/plugin_needs.py:requested_servers`: the not_added needs of the
  published versions of Organization library and company marketplace plugins,
  one row per `integration_catalog.server_identity` key, or one row per catalog entry (`catalog_product_of` of the URL)
  for the servers of the entry, filtered by the page search, with a Set up that
  opens the setup page of the row's catalog entry
  (`lib/customize/paths.ts:setUpCatalogEntryHref`), or else the prefilled add
  form, for global MANAGE_ACTIONS holders
  only; a server that any integration serves, also one that is Off, is not
  requested; a type filter and search. While `setup_reason` is set, `PUT .../availability` refuses only a change that gives more access than now, a new user grant included (`integrations/service.py:set_availability__no_commit`: `check_company_setting_change`, `check_group_setting_changes`; the old `PUT /admin/mcp/server` route saves a shared sign-in's credentials before the access, and a per-user server's admin key after it); `POST /admin/integrations` refuses Required, for everyone or a group, but takes Available group settings and user grants, and the old `PUT /admin/tool/custom/{id}` does not set Required (`default_chat_enabled`). `DELETE .../organization-connection` refuses a Required integration (`integrations/service.py:refuse_disconnect_while_required`).
  The "Add" menu (here and on the Customize
  Integrations tab) has MCP server and Custom API, and Browse the directory
  (`?browse=1`, `lib/customize/paths.ts:browseIntegrationCatalogHref`,
  `sections/integrations/CatalogBrowsePage.tsx`) when the catalog has an entry
  that the user can set up from that panel
  (`lib/integrations/utils.ts:canSetUpCatalogEntry`: `can_set_up_personally`
  on Customize, `can_set_up` in Admin). The Customize directory lists only the
  entries that the user can set up as their own, marks Added the ones that the
  user created, and opens their personal setup. Onyx suggests no public MCP
  servers; admins add those themselves. MCP server and Custom API open the
  add form: one card with the URL, then, after Onyx checks the URL, the name,
  the description and the rest of the form, with the detected sign-in, which
  posts to `POST /admin/integrations`. On both lists the form is a subpage under an
  Integrations > Create breadcrumb, at `/app/customize/integrations/new` or
  `/admin/integrations/new` (`?kind=api`, or the prefill of a plugin link;
  `lib/customize/paths.ts:addIntegrationHref`). Both lists render
  `sections/integrations/AddIntegrationPage.tsx`, which parses the URL with
  `sections/integrations/AddIntegrationForm.tsx:parseAddIntegrationStart`.
  `/admin/integrations/new?catalog=<key>`
  (`lib/customize/paths.ts:setUpCatalogEntryHref`) is the setup page of a
  catalog entry (`lib/integrations/utils.ts:productAllowed`). The page
  decides who an integration is for: Admin sets up for the organization;
  Customize (`/app/customize/integrations/new?catalog=<key>` and the Add
  form, `AddIntegrationForm` with `from="customize"`) always adds the user's
  own private integration, for a manager too, through `POST /integrations`.
  The member create and update routes refuse `auth_mode` shared and
  `organization_fields` (both take it on the admin routes) (`server/features/integrations/api.py:_refuse_organization_sign_in`);
  an older integration keeps a saved shared sign-in until its sign-in changes.
  The Customize Add form offers only the methods No sign-in, API key (the
  user's own key, sent as `user_fields`, saved as the creator's connection in
  the same transaction) and OAuth (Add starts the user's OAuth in the tab that
  the click opened, `lib/integrations/hooks.tsx:useSignInToOwnIntegration`; the
  OAuth client block is the admin's, with its scopes and client
  authentication in the Advanced section), with no account choice. An entry that the user cannot set up shows
  `CatalogSetupRefused`: the reason, Back, and Open Admin Panel for a manager.
  The personal setup page ("Connect <app>") has one sign-in card with the
  logo ("Sign in with <app>"), the Apps card for an entry with more than one
  product (below), and no name field,
  organization OAuth, client fields, access select or Advanced fold. The
  create turns on each selected product that Onyx's client allows
  (`lib/integrations/utils.ts:productAllowed`). Its description reads "Only you can use it." and
  adds "You can share it later." for an action manager, who shares it in
  Admin. Its button (`CatalogSetupForm.submit` with `own`) opens a
  blank tab in the click, creates the integration with the entry's name, then
  starts the user's OAuth in that tab (`lib/integrations/connect.ts:connectWithOAuth`
  with `startUserOAuth`) and opens `/app/customize/integrations/<id>`. A
  failed create closes the tab and shows the error on the page. Creation on Customize starts
  private; sharing is a later step. An entry that needs the organization's
  OAuth client has no `can_set_up_personally`, so Customize shows its card to
  nobody, admins included; it shows only in Admin, Browse the directory. A direct
  Customize link reads "Ask an admin to set it up". `CatalogSuggestion`,
  `CatalogSetupPage`, the directory and the Customize cards read
  `canSetUpCatalogEntry`. Admin always
  opens the create form for a user with `can_set_up`, also when integrations
  from the entry exist; other users read why they cannot set it up. The UI
  shows an app as one integration and never names its MCP servers. An entry
  with more than one product has the Apps card
  (`sections/integrations/CatalogProductPicker.tsx`) between the name and the
  sign-in: folded under the count of apps that the setup adds, it opens to a
  two-column grid of the products with their logos
  (`sections/integrations/integrationLogo.ts:catalogProductLogo`) and a checkbox each. Every product
  starts selected; a product that the client in use cannot serve
  (`productAllowed`) is unavailable, with the reason. The form sends each
  selected product that the client can serve on and the others off, so the
  server creates no row for them (`sections/integrations/CatalogProductPicker.tsx:chosenProducts`).
  The Configuration tab (admin and Customize) shows the same Apps card, with
  its own Save (`save("apps")`), seeded from the saved products that are on; a
  product that a new client can serve stays off until the admin selects it
  (`sections/integrations/IntegrationConfigurationTab.tsx:productOn`). A sign-in
  save sends the products too; with no selected product that the client
  serves, the card asks for one and nothing is sent. The page shows the numbered vendor console steps with
  links; a step that names a value (catalog `shows`: the redirect URI, the scopes or the enable
  command) shows it inside the step, in a read-only field with its copy button inside, and a value
  shows only where a step names it; an entry that
  needs no client and has steps (vendor approvals, such as Linear and Notion) shows them
  under "Before Users Connect" (`sections/integrations/IntegrationSignInSection.tsx:OAuthClientFields`);
  with the organization's own client, a step that shows "Scopes Onyx Will Request" lists the scopes that
  the sign-in asks for, for the selected products, and copies them comma-separated
  (`GET /integrations/catalog/{key}/scopes`, `integrations/service.py:catalog_sign_in_scopes`, which calls
  `connections.mcp_sign_in_scopes` as the sign-in does; only a user who can set up the entry, as for **Set up**); the
  client ID and secret when the entry needs a client and Onyx has none; on cloud,
  the OAuth Client choice "Onyx's client" or "Enter client ID and secret" in the Sign-in
  section (`web/src/sections/integrations/IntegrationSignInSection.tsx` with
  `catalog`; Onyx's client sends `oauth_client` with provider mode `onyx`,
  the own client sends provider mode `discovery` with the client; an entry with
  no client to choose sends a discovery client with none, and the sign-in registers one); and, for an
  action manager, the Access section (`IntegrationAccessSection` with
  `create`, the same one as on Configuration; see below). Set up posts
  `POST /admin/integrations`
  with `config.catalog_key` and `config.products` and opens the Actions tab. The
  admin integration page (`sections/integrations/IntegrationDetailPage.tsx`)
  is a subpage that `sections/integrations/IntegrationsPage.tsx` renders in
  place of the list; `web/src/app/admin/integrations/layout.tsx` keeps that
  page mounted; its header shows the admin state badge. Every integration is
  the organization's: only action managers add one, and the add form has no
  owner choice. A plugin holds skills only. The Overview tab sums up the
  access, with Edit access to the Access section of Configuration for a user
  who manages it. The
  Configuration tab ends with who gets the integration
  (`sections/integrations/IntegrationAccessSection.tsx`, its own Save and
  `useUnsavedChangesGuard`, over
  `IntegrationAccessFields`; its edits are an `IntegrationAccessDraft` over the
  stored access, and `accessChanges` turns them into the write). Both create
  forms render the same section with `create`: the form holds the draft, the
  section has no Save, Cancel or unsaved guard, the stored access is empty
  (Available for a global manager, Off for a scoped one), and Required, for
  everyone and for each group, is off while one organization account signs
  in after Add. It uses the share dialogs' layout (`SharePeoplePicker`,
  `ShareScopeCards`, `ShareLevelField`, `ShareAccessTable` in
  `web/src/sections/modals/`), in Google Drive's order: one add field for
  groups and users; one row for each group setting (a menu of Restricted,
  Available and Required, and Remove Access, which drops the setting) and
  each user grant (Remove Access only); then General access, the access for
  everyone as two scope cards (`ShareScopeCards`: Only those invited is Off;
  with Anyone in your organization, a `ShareLevelField` "For everyone" picks
  Available or Required; read-only unless
  `access_scope.can_set_company_access`). The groups that
  `access_scope.group_ids` allows, from
  `GET /manage/user-groups/minimal?manageable_for=manage:actions` (none
  without EE), can be added; users come from
  `GET /users?manageable_for=manage:actions`: a scoped manager gets itself
  and the members of the groups it manages. A scoped manager sees the group
  rows and user grants outside its scope
  read-only, with no remove or menu, and Save keeps them. Save sends
  `PUT /admin/integrations/{id}/availability` `{state, group_settings,
  added_user_ids, removed_user_ids}` in one write, with only this admin's
  own changes (`state` only when Everyone changed). A user who can see the
  integration but cannot manage it gets the section read-only: the same group
  and user rows, with no Save and no user or group fetch. While the setup is not done (any `setup_reason`), the server refuses a
  change that gives more access than the saved access
  (`integrations/service.py:set_availability__no_commit`), and the section
  mirrors it with one pure check of the whole draft with each edit
  (`sections/integrations/IntegrationAccessSection.tsx:widensAccess`, the `widens`
  prop of `IntegrationAccessFields`): an Everyone or group choice that makes the
  draft give more access (a group with no setting of its own has the stored
  Everyone setting before and the draft one after) is off with a tooltip, a group
  remove that would do so has no Remove Access, a new group starts Restricted
  when Available would, and a user with no saved grant is off in the add field
  (`SharePeoplePicker` `userBlockedReason`). The detail page `/admin/integrations/[id]` edits
  the name in place in the page title (`CustomizePanel` `onTitleSave`, the
  opal `SettingsLayouts.Header` trail title through `Content` `onTitleSave`:
  Save or Enter saves, Cancel, Esc or a click away cancels, and the error of
  `lib/integrations/hooks.tsx:useRenameIntegration`, such as for an empty
  name, shows under the field with the typed name). Its Overview has a Needs setup card whose button
  opens Configuration, then two columns (`DetailColumns`; the facts go
  under the other cards below the lg breakpoint):
  `sections/integrations/IntegrationDetailsSections.tsx` edits in place the
  server URL of a custom MCP server (`IntegrationUrlInput` over
  `useIntegrationUrlCheck`: Enter, or a blur with a change, runs the MCP probe
  and saves a URL that passes; a failed check keeps the typed URL with its
  error, and Esc or a blur goes back to the saved URL), the description (the
  row pencil, Save, Cancel or Esc, and an inline error) and, for an API, the
  endpoints or schema (`RestEndpointFields` / `GraphQLFields`, with its own
  Save and Cancel); a new URL asks first when users must connect again, and
  Cancel there keeps the saved URL. The facts card shows the type, the
  sign-in, the organization account state of a shared sign-in, the access
  summary and added by, each row through `DetailSectionRow`, whose
  `edit` pencil opens the Sign-in or Access section. Every save goes through `useSaveIntegration`, which refreshes
  the lists and, after a config change, the actions.
  Configuration (sections in the order Apps, Access, Sign-in, Advanced;
  `sections/integrations/IntegrationConfigurationTab.tsx:configurationSections` decides which show,
  and Customize shows the tab only when one does; each section passes its
  Cancel and Save as `save` (`sections/customize/DetailSection.tsx:DetailSectionSave`),
  and the footer row, with its `note` such as the Sign-in note, opens
  through `Presence` only while that section has unsaved changes or other
  `footer` content, such as an error; a clean card ends after its fields): each draft
  is `draft | null` over the saved value, and a save sets it back to null,
  as in `IntegrationAccessSection`. Advanced
  (`sections/integrations/IntegrationAdvancedSection.tsx`, folded, its header
  only "Advanced"; `advancedFields` decides what it holds) has the Scopes and Client
  Authentication of an entered client or machine to machine, the read-only
  client authentication of an own client, the read-only endpoints of a
  registered client, and the MCP Transport of a custom MCP server. Its one
  PATCH sends the saved sign-in with its changed scopes and client
  authentication, and the transport with the saved URL; the Sign-in Save
  sends its own fields with the saved scopes and client authentication. A
  new method, account, client choice or client ID instead sends the page's
  scopes and client authentication with it, and Advanced has no sign-in Save until then. A
  scope change asks before users must connect again; a client authentication
  or transport change does not (a transport change loads the tools again).
  The tab checks a custom MCP server once (`sections/integrations/signIn.ts:probeServer`), when it
  first shows for a user who can manage the integration, and passes the
  result to the Sign-in section; a catalog integration keeps
  its own transport, and one with more than one product has the Apps
  section, and a change of its client sends each selected product that the
  new client can serve on, and the others off; sign-in settings (Scopes only
  for manual OAuth and client credentials: a DISCOVERY sign-in asks for the
  scopes that the server publishes) and the organization connection (no Disconnect while the
  integration is Required for the company or a group: a line says to change
  the access first, and the server refuses the DELETE); a catalog integration keeps its
  saved sign-in on a save that does not change it (a change sends `onyx` for
  Onyx's client, else `discovery`) and, when its saved sign-in is Onyx's
  client, OAuth discovery or none, shows who signs in and, when it needs a client or has
  steps, the vendor steps and (with a client) the client ID and secret as Level 3 of the
  Sign-in section (`sections/integrations/IntegrationSignInSection.tsx`), behind "Enter
  client ID and secret" when Onyx has its own client; the draft's `client`
  (`sections/integrations/signIn.ts:SignInClient`, `own` for the
  organization's own client, set when the draft is built whenever
  `lib/integrations/utils.ts:ownClientRequired`) is the one source of the
  client choice, and `productAllowed` in that module decides which selected products can be on on both pages, from the catalog
  product flag, so a switch back to Onyx's client turns off the products
  that it cannot use; a server that matches the catalog with another saved
  sign-in, such as a manual OAuth client, shows the regular sign-in fields) and Actions (one settings card with "Default
  for New Actions" and "Users Can Save Always Allow", then one multi-select
  table of every action, ten rows a page, also for a catalog integration with
  many servers, each Allow, Ask or Blocked; a bulk bar sets one permission
  for the selected rows; each change saves at once; the web never parses an
  action key). The tabs stay
  mounted, so a tab switch keeps a draft. The name (in the page title), the
  server URL and the description save in place on Overview, the server URL
  only after a passed check; the sign-in Save sends the sign-in fields only when they changed, because the backend replaces each
  one it gets; the Apps and sign-in saves send only the products that change.
  The Apps Save waits while a client change is unsaved, so the sign-in save
  sends the client and the products together.
- **A full admin turns a plugin on for Default Chat.** Default Chat is the chat
  with no custom agent. The switch on the plugin and the tool list in Admin >
  Chat Preferences change the same selection, so a change in one shows in the
  other. A scoped action manager can edit a plugin but cannot change Default
  Chat. When a server needs sign-in, enabling it opens authentication first.
  If sign-in fails or is cancelled, the tools stay off.
- **A member** opens Customize from the rail. It links directly to Skills
  (`/app/customize/skills`) or returns to the last page in Customize.
  `/app/customize` still redirects to Skills. `/app/plugins`, `/app/plugins/[id]`
  and `/craft/v1/plugins` keep their query on redirect in `web/next.config.js`.
  Each tab (Skills, Integrations and Plugins) has a loading boundary so Next can
  prefetch the layout that renders the list and its loader.
  The sidebar is navigation only: one link per tab
  (`sections/customize/CustomizeSidebarContent.tsx`). After Skills or Plugins loads, the sidebar
  also loads the integration catalog into the same SWR cache as Integrations.
  A peek from chat skips this request. `/app/customize/{tab}/installed`
  redirects to the tab (Skills and Plugins: its Your page, `?section=yours`). Every tab is drawn by
  `sections/customize/CustomizeList.tsx:CustomizeCatalog` from the page's
  placed rows: Your …, From your organization, From your marketplaces (Skills and Plugins)
  and From Onyx (`CatalogSectionBlock`), each with up to 8 rows and Show all, which
  opens the section's own page on the list route (`?section=`, kept for the
  list crumb by `sections/customize/useListCrumb.ts:CUSTOMIZE_LIST_PARAMS`) with search and
  paging (`lib/customize/catalog.ts:CATALOG_PAGE_SIZE`); the Your page splits
  Active and Not active. The From your marketplaces page has one section per marketplace
  (from the page's `marketplaces` prop, the company's first), each with Show all to that
  marketplace's own page (`&marketplace=<id>`); an unknown id shows a
  not-found page. One pure function,
  `lib/customize/placement.ts:placeItem`, places a skill, plugin or
  integration from the API's fields (section, active, source, states, the one
  action and whether the user can disable it), and the catalog writes each
  row line under the heading the row shows under
  (`sections/customize/PlacementRow.tsx:usePlacementLine`: no kind word, a
  page's `linePrefix` such as a plugin's contents first, and nothing that
  repeats the heading, such as the organization's source under its own
  section or Off under Not active).
  `sections/customize/PlacementRow.tsx:RowControl` draws the row: a "+" that shows on
  hover or focus in the From sections and at rest, in place of "…", in Your … (`Hoverable`; the card fills its grid
  row, `SelectCard` `height="full"`), Reconnect or Finish
  setup as labeled buttons, everything else in "…" (Share, Move to or
  Request for organization, Manage in Admin, Manage or View marketplace by
  the marketplace's `can_manage`, Disable, Delete;
  `lib/customize/hooks.ts:useSkillActions`, which the item's page shares). A search lists the matches
  of every section, then the skills inside the user's plugins as "Part of
  {plugin}" with Manage plugin, or View plugin when the user cannot turn the
  plugin off. The search is `?q=` (`sections/customize/CustomizeList.tsx:useCatalogQuery`).
  The list keeps its query in
  `sections/customize/useListCrumb.ts:customizeListQueries`, so a subpage's list crumb
  (`useListCrumb`) returns to the list with its section page, marketplace and
  search, at its first page; the sidebar and tab links
  open it fresh. The lists on detail pages, previews and confirm dialogs show
  ten to a page: tables through `sections/customize/AdminTable.tsx` (an Opal
  `SearchableTable`, with no bar above a list that has no search), card and line lists through
  `sections/customize/PagedList.tsx` (`lib/customize/catalog.ts:LIST_PAGE_SIZE`). A card has the icon,
  name (a link to the item's page, which is the card's keyboard and
  screen-reader path; the card answers mouse clicks only), description and
  its control (`sections/customize/PlacementRow.tsx:RowControl`); an
  integration card has its member state (below). The skill and plugin
  pages take their status badge from
  `lib/skills/hooks.tsx:useSkillStatusBadge`, and their Enable or Disable from
  the row's place (`sections/customize/skillToggle.ts`); the
  integration cards and page take their Required badge from
  `sections/customize/CustomizeList.tsx:useRequiredBadge`. The admin Skills, Plugins and Integrations
  pages use the same header (`sections/customize/CustomizeLayout.tsx`) and
  filter their table in the table bar
  (`sections/customize/AdminTable.tsx:AdminSourceFilter`): Skills and Plugins
  by marketplace, Integrations by type. The Plugins
  tab (`sections/customize/CustomizePluginsPage.tsx`) places each plugin of
  `lib/plugins/directory.ts:memberPluginEntries` that the panel shows
  (`lib/plugins/directory.ts:panelShowsSkill`: given to the user, and
  available) with `placeItem({ kind: "plugin" })`: Your plugins, From your
  organization (the library and colleagues' shares), From your marketplaces
  (company and personal marketplaces, with the repository on the row) and
  From Onyx. Its row line
  starts with the plugin's contents ("3 skills · 1 integration · 1 hook"),
  then the source where it adds to the heading and the states that matter
  (Required, Needs {integration}, Has errors). The "+" (Enable {name})
  enables the plugin in one click, and the turn-on dialog below opens for the needs it leaves unmet. The row's "…" has Share, Move to or Request for
  organization, Manage in Admin (a custom plugin, the user's own too, for a
  user who opens the admin plugins; a built-in has none), Manage or View
  marketplace (the marketplace's own page, by its `can_manage`), Disable and
  Delete. The plugin's page has Enable plugin or Disable plugin (`sections/customize/skillToggle.ts`; a
  Required plugin has the badge and no button). A built-in plugin
  (deep-research) is in Your plugins, always on, and its page is read-only. A plugin card shows a
  "Partly supported" tag when a part of the plugin does not run in Onyx
  (`lib/plugins/support.ts:isPartlySupported`: unused parts, local stdio MCP
  servers, skipped hook entries); on hover the tag names those parts and says
  that the skills work, and the Overview's "Not used in Onyx" lists
  them. The add-marketplace form has a button that fills in Anthropic's
  `anthropics/claude-plugins-official`. Its Add menu has Upload plugin, a
  divider, Add marketplace and Manage or View marketplaces (Manage for an
  organization-wide plugin manager, also before a marketplace exists, or a
  user who can manage a marketplace, by `can_manage`; only Add marketplace on
  the admin panel, whose header has its own Marketplaces button); a user who
  cannot add plugins gets a header button to the marketplaces with the same
  label. There is no Marketplaces entry in the sidebar.
  Upload plugin opens the
  upload form (`sections/plugins/UploadPluginForm.tsx` through `sections/plugins/UploadPluginFlow.tsx`) as a
  subpage at `?create=` (`lib/customize/paths.ts:createPluginHref`) under the
  trail Plugins, on both panels. Upload New Version opens the
  same form at the plugin's `?upload=`, under Plugins › {plugin}
  (`sections/customize/CustomizePanel.tsx:CreatePageChrome`). The list leaves out skill-kind entries (one
  SKILL.md at the bundle root; they are on Skills), and an admin's list
  leaves out the plugins that are not `member_visible`. A card or row opens the plugin
  as a subpage: `web/src/app/app/customize/plugins/layout.tsx` keeps the page
  mounted, `[pluginId]/page.tsx` renders nothing, and the page renders
  `sections/plugins/MemberPluginDetailPage.tsx` in place of the catalog, which
  `CustomizeDetailLayout` draws in `CustomizePanel` under the trail Plugins
  (also for a synced one, whose Overview names its marketplace as its Source
  fact, `sections/skills/useSkillAudience.ts`). Its detail header has the
  gear ("Manage in Admin", on the Customize panel only, for a custom plugin,
  the user's own too, and whoever can open the admin plugin page; a built-in
  has none: `lib/customize/hooks.ts:useSkillActions`), the
  trash (Delete plugin), Share, Enable or Disable, and "…" with Upload New
  Version (through `sections/plugins/UploadPluginFlow.tsx`, for an uploaded
  plugin that the user can edit), Move to or Request for organization and
  Manage or View marketplace. An owner or editor also gets a
  Files tab: the files of a version picked from a list, the current one at
  first, in the tree and viewer of the skill page's Contents tab, as tall
  as the window (`sections/skills/VersionFiles.tsx`). An owner or editor
  also gets an Activity tab (`sections/plugins/PluginActivityTab.tsx`,
  `GET /plugins/{id}/activity`): the saved versions, the publish requests
  and the decisions that the version and review request rows record,
  newest first. Only a user with global `MANAGE_PLUGINS` gets the email
  of the admin who made a decision. The Overview lists
  every skill, ten to a page (`sections/customize/PagedList.tsx`), so the
  plugin has no Skills tab (`?tab=skills` opens the Overview), and the
  first three needs with a Show all link to their tab. Each skill row shows the skill's
  chat name with the chat trigger (`lib/chat/mentions.ts:MENTION_TRIGGER`)
  and opens the skill, and a plugin with one chat name has it as a fact to copy. The Integrations,
  Hooks, Versions and Activity tabs are tables with no search. A plugin's
  skill subpage has the trail Plugins › {plugin}, a
  one-line subtitle, "Part of {plugin}" linked to the plugin, its "Use in
  chat" name as an Overview fact, and the "added with the whole plugin"
  note as the tooltip of Enable plugin / Disable plugin. Its Contents tab has
  Download and the plugin's versions that the user may read (the one they
  run and the earlier ones, `?version=`); each version, the running one
  too, shows the skill's SKILL.md and files from that version by its ID. A detail header
  holds only the title, the badge, one short subtitle line and the actions;
  facts go on the Overview. The title badge
  (`lib/skills/hooks.tsx:useSkillStatusBadge`, shared with the skill page)
  is Has errors while the version that the user runs has errors
  (`is_valid` false), also for a required plugin, with no toggle; else
  Required. On Customize, a plugin that the user
  was not given (`member_visible` false: a manager sees it outside its
  audience; `lib/plugins/directory.ts:panelShowsSkill`) shows the
  not-available page, its skills too;
  the admin page manages it with no install state. A needed integration that is
  not added links a user who can set it up to the setup page of its catalog
  entry (`/admin/integrations/new?catalog=<key>`) when one serves it, else to
  `/admin/integrations/new` with the name, URL and `return_to` the plugin page.
  Admin Panel → Plugins (`/admin/plugins`, full admin panel access) renders the
  same page (`CustomizePluginsPage`): the Customize header
  (`sections/customize/CustomizeLayout.tsx`) with Add and Manage marketplaces,
  the shared admin table with the search, the marketplace, group and audience filters, a
  Users (30d) column for an organization-wide plugin manager
  (`lib/skills/hooks.tsx:usePluginUserCounts`, `GET /plugins/usage`) and the
  bulk "…" menu in its bar, every plugin, also the ones that are
  not `member_visible`, except the plugins of another user's personal GitHub
  marketplace (`db/plugin_access.py:not_others_personal_marketplace`), and the
  marketplaces as the same subpages as the tab (the Manage marketplaces button in its header). For an
  organization-wide plugin manager the header also has Requests, with the
  count of the publish requests that wait, and Policy. Each opens a subpage
  under a back link to the Plugins list (`?requests=` and `?policy=`,
  `lib/customize/paths.ts:pluginAdminPageHref`,
  `sections/plugins/PluginAdminPages.tsx`): the publish requests, with a
  search over the name and the author and their
  review dialog, and the publishing, default access, sharing and hook
  settings. The admin panel shows the
  plugins in `sections/skills/AdminSkillsTable.tsx`, not in groups; the
  marketplace filter groups its options by owner
  (`lib/customize/sources.ts:marketplaceFilterGroups`): From your
  organization (Organization library, Made by members, each GitHub
  marketplace) and From Onyx (Onyx library). Every built-in is in the Onyx
  marketplace, which is code with no row
  (`skills/built_in.py:ONYX_MARKETPLACE_ID`, `MarketplaceKind.ONYX`, on
  `SkillResponse.marketplace`). A built-in row only opens, and shows no version.
  Rows the admin owns or edits (`lib/skills/sharing.ts:canManageSkill`) can be
  selected; the others show a disabled checkbox whose tooltip says why
  (Opal `selectDisabledReason`). The selection gets the Admin
  Skills bulk actions (`sections/skills/usePluginBulkActions.tsx`:
  Installation for an organization-wide plugin manager, the same submenu as
  a row's (`lib/skills/hooks.tsx:useInstallationMenuItem`), Share, and
  Delete with a confirm that lists the plugins, all through
  `POST /plugins/bulk`), with plugin copy
  (`plugins.bulk`). Share takes the row menu's rule (`canShareSkill`: never
  a personal marketplace's plugin), and **Everyone** needs
  `canChangeOrganizationAccess` for every selected row (never a synced one).
  A row's Delete opens the same confirm for that plugin.
  Search (on both Plugins pages, one matcher in `lib/customize/plugins.ts`) also matches the names
  of the skills in a plugin, the owner email and the shared group names, as Admin Skills did. A source pill keeps the selected rows that stay visible. A failed `GET /plugins`
  shows an error in place of the list; the marketplaces stay reachable.
  `/admin/plugins/[pluginId]` opens `MemberPluginDetailPage` as a subpage in place of the admin table
  (`web/src/app/admin/plugins/layout.tsx` keeps it mounted). These pages read their panel from the path
  (`lib/customize/hooks.ts:usePanel`), so the links, back links, the
  upload redirect and the delete redirect stay in the admin panel
  (`lib/customize/paths.ts:pluginHref`, `pluginsHref`, `marketplacesHref`). A plugin holds custom skills only; there is no
  "Add integration" in its Add menu. Integrations
  (`sections/customize/CustomizeIntegrationsPage.tsx`, rendered by
  `app/app/customize/integrations/layout.tsx` so it stays mounted) lists the
  integrations that `GET /integrations` returns in three sections
  (`sections/customize/CustomizeList.tsx:CustomizeCatalog`), each placed by
  `lib/customize/placement.ts:placeItem`. Your integrations holds what works
  or worked: connected ones, then (Not active) an expired sign-in with
  Reconnect and the user's own private integration that was never signed in
  with Finish setup; rows that need the user sort first. From your
  organization holds every org integration the user has not connected, with
  Connect. From Onyx holds each entry of `GET /integrations/catalog` with
  `can_set_up_personally`, unless an integration of that entry already lets
  the user sign in as themself (the user's own private one, or one with a
  sign-in for each user that is set up for them;
  `lib/customize/integrations.ts:fromOnyxEntries`). Its Connect on an entry
  with no apps to choose creates the user's own integration and signs in from
  the click (`lib/integrations/create.ts:catalogCreateRequest`); otherwise
  Connect, and the row always, open the personal setup page in Customize. An org setup the admin has not
  finished shows only where Required ("Your admin must finish setup"), and a
  `no_access` row not at all. Each
  section shows 8 rows, then Show all (`?section=`); the Your integrations
  page splits Active and Not active. A row's line names its source only
  where the heading does not (`usePlacementLine`): "From your organization"
  or "By you" in Your integrations, then Required, Sign-in expired or
  Not signed in (a row with Finish setup). Page loading and the load error come from `GET /integrations`
  only: while the catalog loads or after it fails, the list shows without
  From Onyx. The Customize Add menu has MCP server and Custom API; Browse
  the directory (`?browse=1`) is in the admin Add menu, and its route stays;
  in Customize its cards say Connect, in Admin Set up.
  Members connect; admins set up. One verb pair, Connect and Disconnect, is
  on every member surface (rows, pages, the chat connect card and prompt,
  the composer menu and plugin needs). A row's controls
  (`sections/customize/IntegrationAccessControls.tsx:IntegrationRowControl`
  over `RowControl`): Connect is a "+" that shows on hover or focus,
  Reconnect and Finish setup are labeled, and main's "…" menu
  (`sections/integrations/IntegrationAdminMenu.tsx`, with the items of
  `sections/customize/IntegrationAccessControls.tsx:useIntegrationMenuItems`, which the page
  shares) holds Move to
  organization (the user's own private integration) or Manage in Admin (an
  org integration), both for a user who manages it (`access.can_manage`)
  and both to its admin page; Move to organization opens it at the Access
  section (`lib/integrations/utils.ts:integrationSectionHref`,
  `?tab=configuration&section=access`), which the admin page scrolls to and
  focuses with `useOpenConfiguration`. Then come Disconnect (disabled with
  "This integration is required by your organization." when Required; it
  asks for confirmation when a plugin needs it, below) and Delete (the user's own
  private integration, `useOwnsPrivateIntegration`; always the member
  route). Elsewhere the one member control is
  `sections/plugins/IntegrationConnectButton.tsx` (the chat connect card,
  the required gate and plugin needs): Connect when Not connected, else the
  reason line; it never renders Disconnect. The
  Customize and admin page headers take their primary toggle (Connect or
  Disconnect) from one function,
  `sections/customize/integrationToggle.tsx:integrationToggle`, over the
  user's `OwnConnection`; Customize decides Connect with the same
  `lib/integrations/connect.ts:canConnect`. Disconnect of a connected
  integration that an enabled plugin of the user needs asks first, from the
  header or the row menu (`lib/integrations/hooks.tsx:useIntegrationDisconnect`,
  main's `ConfirmationModalLayout`: "Disconnect {name}?", naming the plugins
  that may stop working, `MemberIntegration.used_by_plugins`, which
  `integrations/plugin_needs.py:with_plugin_users` fills for
  `GET /integrations` and `GET /integrations/{id}`); the plugin's needs then
  show it unmet with Connect. With no such plugin it disconnects at once.
  Disabling the plugin does not disconnect;
  on `IntegrationConnectButton`, where a member would read "Ask your admin to set this up", a user who can set
  it up gets Set up (the integration's configuration or the entry's setup page). The copy of each state and reason code comes from
  `sections/integrations/integrationLabels.ts:useIntegrationStateCopy`, the
  same words on every surface; a code the client does not know shows the
  service's `message`. `onyx_login_unavailable` (an Onyx login with no
  working Onyx token) has no Connect and tells the user to sign in again with
  SSO; `memberReasonColor` shows it in the error color on cards, the page,
  the chat connect cards, the connect modal and plugin needs. Connect (`lib/integrations/hooks.tsx:useIntegrationConnect`, rendered by
  `sections/plugins/IntegrationConnectButton.tsx`)
  is the user's own sign-in when the integration needs one
  (`lib/integrations/connect.ts:connectStep` is "sign_in": OAuth in a tab opened
  inside the click, or the API key form); the server turns the integration
  on when the sign-in completes. When the saved connection works ("turn_on",
  also for an individual sign-in), it is `PUT /integrations/{id}/enabled`,
  which refuses an individual integration whose connection does not work.
  Disconnect (`lib/integrations/hooks.tsx:useIntegrationDisconnect`) is `DELETE /integrations/{id}/connection`,
  which turns it off and deletes the user's own connection. The member page of a
  catalog integration shows no server URL and no product names
  (`MemberIntegration.products` stays in the API). Logos of
  catalog entries and of the integrations from them come from
  `sections/integrations/integrationLogo.ts:catalogLogo`.
  The integration page's status line (`IntegrationStatus`) shows the state
  and the reason line; the Overview's Sign-in fact (`AccessMode`) names
  Shared or Personal access, with a tooltip; a migrated custom app in
  individual mode whose member saved no values calls with the organization
  values (`status.uses_organization_connection`), so the fact names Shared
  access. A row's description is the reason line where Connect cannot help,
  else the integration's own description, else its kind
  (`lib/customize/hooks.ts:useIntegrationDescription`); catalog
  cards in a section are all one height (`CardGrid` `equalRows`). The
  header has
  **Manage**, before Add, to `/admin/integrations`
  for that user. Each logo comes from `sections/integrations/integrationLogo.ts`
  (server host, then a brand word in the name, else the kind's
  icon), also on the admin list and detail page.
  `GET /integrations` returns the integrations the user can use, then each
  one an admin made available only to groups the user is not in. Those come
  as `not_available` rows with no configuration, connection or owner
  (`integrations/service.py:_no_access_views`). The creator of an
  integration has access to it, so such a row is never `created_by_you`. The
  Integrations tab does not list them.
  An Off integration that is not given to the user stays hidden.
  Members share nothing. A row opens
  `/app/customize/integrations/[id]` (`sections/customize/CustomizeIntegrationPage.tsx`)
  as a subpage under Integrations > name (`sections/customize/CustomizePanel.tsx`): the name,
  the Required badge beside it and the status line (`IntegrationStatus`), then
  the detail header: the gear (the Configuration tab of the user's own
  private integration, else "Manage in Admin" for a manager), the trash for
  the own private integration, the toggle (Connect, Reconnect or Finish
  setup as the row names it, or Disconnect), and "…" with Move to organization for a
  manager's own private integration and Disconnect of a sign-in that broke.
  The API key form names the verb of the control that opened it
  (`IntegrationCredentialsModal` `verb`: Connect, Reconnect, Finish setup;
  `sections/customize/IntegrationAccessControls.tsx:connectVerb`). The body lists the plugins
  that use it (`UsedByPlugins`), and says why the
  user's own shared integration is locked only when the header has no
  Manage in Admin. Actions
  (`sections/customize/MemberActionsTab.tsx`, on the admin tab's table
  `sections/integrations/IntegrationActionsTable.tsx`: search, the type
  filter, ten a page, no selection; Admin Setting is the admin's value as
  a read-only `PolicyToggle`; Your Setting is an Allow/Ask/Blocked toggle
  that shows the user's own value, else the admin's, and none on an
  admin-blocked row; Allow is disabled where it would loosen a value
  that the user cannot loosen; the Set all toggle in the table bar shows
  the value of the rows that the type filter and search show, or none when
  mixed, and changes only those rows (the table hands them to
  `headerActions`); a line
  counts the admin-blocked actions; a choice shows at once, saves in
  the order made, and goes back if its save fails) are on an Actions tab
  (`?tab=actions`) that shows when the integration has actions or the actions
  failed to load (with Retry); Connect and Disconnect revalidate
  `integrationActionPolicies(id)` with the list, so the tab shows after the
  first sign-in. The Overview tab has the
  description ("No description." when empty) beside the facts (type, sign-in: "Your key" or "Your account"
  for the user's own sign-in, `sections/customize/IntegrationAccessControls.tsx:AccessMode`, and the URL
  only for the user who added it) and the plugins
  that use it. The user's own private integration (`useOwnsPrivateIntegration`:
  `private_to_you`, which the member list sets with the member routes' rule
  `own_private_integration_ids`, and create:integrations) also has a Configuration tab
  (`?tab=configuration`), the admin `IntegrationConfigurationTab` with `own`: it reads
  `GET /integrations/{id}/configuration` and saves through `PATCH /integrations/{id}`
  (both gated by `owns_private_integration`), with no organization account row
  and only the personal sign-in options. Only this
  integration edits its name in the title and its URL and description on the
  Overview (`IntegrationDetailsSections` with `own`), with an Edit link to its
  Sign-in section, and has Delete on Customize, on the member routes, for a
  manager too. Other integrations show the description read-only beside the
  facts; both go through `sections/customize/CustomizeDetailLayout.tsx:DetailOverview` (the own
  integration's editable cards as its `main`). A sign-in change confirms the
  disconnect of the user's own connection (a change to No sign-in says Onyx deletes the
  saved key or sign-in), and a save to a personal key or OAuth says to connect now. The user's own integration that is not private
  (shared, or create:integrations removed) shows a note why. The add page
  (`/app/customize/integrations/new`) sends a user without create:integrations to the
  list with an error toast. The admin sets the
  policy only on `/admin/integrations/[id]`. A plugin that holds one skill
  opens that skill's page. When the admin lets users save it, each action that asks offers
  Allow (saved as Always allow). A user with manage:actions adds an
  integration from the Integrations Add menu.
- **In chat**, the tools popover lists the current agent's connected integrations
  in a view of the same menu (`lib/integrations/hooks.tsx:useChatIntegrationsView`). A chat has no switch of its
  own. The default agent uses each integration that is on for the user (Customize). A custom
  agent uses each linked integration the user can access, whatever the Customize choice
  (`integrations/policy.py`). The approvals menu of the composer
  (`sections/approvals/ChatApprovalModeMenu.tsx`) sets the chat's approval
  mode in `tool_options.approval_mode`: Manual (stored as `default`) or Auto.
  A new chat takes the mode last picked for a new chat, kept for each account in
  `localStorage` (`lib/tools/hooks.ts:readNewChatApprovalMode`), unless a
  configuration handed off to the new chat carries its own mode.
  It shows only when an Auto Approve Model is set. An "integrations need sign-in" prompt lists
  the integrations that are on and need the user to connect. An integration with no usable
  credential gives the model no action, so the user can keep chatting.

---

## Scope

This component owns the plugin admin directory and editors, the member plugin
directory and its connection states, member OAuth in a new tab, and the
suggested-server catalog. It also owns two rules whose backend code other
components map: the Default Chat selection of plugin tools, and per-user plugin
preferences (`db/plugin.py:set_plugin_preferences__no_commit`).

Its neighbours own:
- [[mcp-and-custom-tools]]: the plugin API, credentials, setup and tool sync.
- [[agents-personas]]: the default assistant and its `Persona__Tool` rows.
- [[chat-preferences]]: Admin > Chat Preferences, the other editor of the
  Default Chat tool list.
- [[sandbox-egress-proxy]]: what an action policy means at request time in the
  sandbox proxy, and approvals.
- [[chat-frontend]]: the composer that hosts the plugin menu.

---

## Architecture

**Admin flow.** `web/src/sections/integrations/IntegrationsPage.tsx` lists
integrations. `web/src/lib/integrations/hooks.tsx`, `web/src/lib/integrations/svc.ts`
and `web/src/lib/integrations/types.ts` follow the integration API. The add form
(`sections/integrations/AddIntegrationForm.tsx`, opened by
`sections/integrations/AddIntegrationMenu.tsx`, which also opens Browse the directory,
`web/src/sections/integrations/CatalogBrowsePage.tsx`) is one page that grows.
It opens on the main card (`IntegrationIdentitySection`) with only the URL
focused, Continue at the end of its row and no Add; Enter also checks it, with
a spinner in the field. The URL row is
`sections/integrations/IntegrationUrlInput.tsx` (states `editing`,
`checked` with a pencil, `changed` with a refresh icon, `checking` with a
spinner), driven by `sections/integrations/useIntegrationUrlCheck.ts`, which
the Overview URL row shares: a pencil or a click edits the URL with the caret
at the end; Enter checks it, and so does blur when it differs from the
checked URL; a failed check keeps the typed value and its error; Escape, blur
with no change or blur after a failure returns to the checked URL. The first check that passes shows the name and description in the
same card with a Continue at its end (Enter in the name does the same; an
empty name shows its error and takes focus). Continue shows the other
sections through opal `Presence` (`delay` staggers them), focuses the first
Sign-in control, and brings the footer's Add: for a custom API an endpoints card with `RestEndpointFields` or
`GraphQLFields` (the fields of Configuration), then Sign-in, Access and, last,
the Advanced section when it holds a field (the transport of an MCP server,
or the client settings of the chosen OAuth client); the catalog setup page
ends with it too. The
sections never go away again. A URL that differs from the checked one locks
them in a `ReadOnlyRegion` with their drafts until a check passes; Enter checks
again also the same URL, and a check again shows its spinner for at least
300 ms. Each field holds a draft that is null until the user changes it, and
otherwise shows what the last check found. A check of the same URL and spec
keeps the endpoint, schema, operation and transport drafts and the typed key;
another URL or spec drops them. The name, description and sign-in drafts stay
on every check. Add with a missing field scrolls to the first error and
focuses its field (`lib/integrations/create.ts:revealFirstError`, also on the
catalog setup page). A spec that the check imported shows read-only in the
endpoints card (`RestEndpointFields` `spec`), with Replace for the import. The title stays the type's title, and
Cancel asks first (`useUnsavedChangesGuard`) once the form has data. The create
page, the catalog setup page and the detail page use the same section frame,
`sections/customize/DetailSection.tsx:DetailSection` (a card with no visible
title, a `region` named by `aria-label`). A picked
spec file is checked at once. The catalog setup page has no URL step and shows every section at once. It orders the main card
(name, description), the Apps card (with the no-app error in its footer), Sign-in
and Access. Both create forms finish through
`lib/integrations/create.ts:useFinishIntegrationCreate` (sign-in tab, create,
list refresh, own sign-in or organization consent, `returnTo`, detail page
on the tab that `setup_reason` needs, with `?test=1` unless the sign-in is
for each user, whose admin account is not connected yet), show a create error in
the Sign-in section, and take the Required clamp from
`IntegrationAccessFields` (`createSignIn`, `sections/integrations/signIn.ts:setupPendingAfterAdd`).
`useFinishIntegrationCreate` sends the Access draft in the create body:
`state` only when the admin picked one, `group_settings` and
`added_user_ids` (`IntegrationCreate` extends `IntegrationAccessGrants`, as
`IntegrationAvailabilityUpdate` does). `create_integration__no_commit` checks
them with `check_grant_scope` (as `set_availability__no_commit`) and saves
them in the transaction of the integration; a personal create refuses them,
and `admin_api.create_and_commit` refuses a Required group setting, as a
Required company setting, while the setup needs something.
An MCP URL goes through `POST /mcp/probe` for the transport and the
sign-in. The suggested name is the server name, else the probe's
`resource_name` (`oauth` and `auth_unknown`), else the host, and empty for an IP address or `localhost`. An `unreachable` probe keeps the typed URL with the error under it, so a first check stays on step 1.
The form passes the probe to the Sign-in section, which shows what it found
as green Recommended badges: on the method in the list and in the closed
select, and on the OAuth client that `mcpSignIn` picks. Only a check that
found no answer (unreachable, forbidden or an unknown sign-in) shows a
warning, right above the section footer; there is no "What Onyx Found" card
for an MCP server.
`sections/integrations/signIn.ts:mcpDetected` recommends a method only for a public server or
found OAuth metadata, and `mcpRegistrationUnavailable` turns off "Register
automatically", with the reason as the option's description, when the probe
shows no registration or no answer. A custom MCP server offers three OAuth
clients: Register automatically (`discovery`, no client), Enter client ID and secret
(`own`: `discovery` on the wire with the admin's client ID and secret and no endpoints; Onyx reads
the endpoints and the client authentication from the server at sign-in, shown as a read-only
Client Authentication row) and Enter all details (`manual`). Each option has a description line,
and the own client is off with the reason when the server publishes no metadata.
`sections/integrations/signIn.ts:mcpSignIn` picks the first for
registration, the second for metadata with no registration and the third for
no metadata. The draft holds one `client` field, which `signInPayload` and
`signInDraftFromDetail` map to and from the wire `provider_mode`; a saved discovery
client with a client ID reads as `own`. Machine to machine keeps the client, so
`draftOf` restores the client choice on a switch back, and it fills blank entered
endpoints from the checked server (`mcpSignIn` of the create probe or of Configuration's check). The backend accepts it as is
(`integrations/service.py:_validate_sign_in`), and the MCP sign-in uses the
entered client at the discovered endpoints
(`integrations/connection_models.py:is_entered_client`). The admin view
sends a client ID and secret only for a manual or entered client, so a
registered (DCR or CIMD) client reads as Register automatically.
Discovered http OAuth endpoints are not prefilled (`sections/integrations/signIn.ts:isHttpsUrl`; the
server takes only https for a manual client). The sign-in of a custom API
comes from what detection found: the scheme that an imported spec's `security`
requirements ask for (top level, else the most common one of the operations; a
`{}` requirement gives No sign-in; with no requirements, the first scheme that
Onyx supports) (`integrations/openapi_endpoints.py:detected_sign_in`, read by
`sections/integrations/signIn.ts:signInDraftFromDetected`) selects its
sign-in, a GraphQL endpoint that refused introspection with `needs_key`
starts at one API key for everyone, and else the API starts at No sign-in. A custom API URL or uploaded spec goes through
`sections/integrations/detectApi.ts`: `POST /integrations/openapi`,
then `POST /integrations/graphql`, else a REST base URL that
takes endpoint lines (`EndpointLinesField`). Only a 400 answer means "not
this kind": a non-2xx answer to the spec GET is a 400, so detection tries
GraphQL next, after the import tries `SPEC_DISCOVERY_PATHS`. A 502 from the
spec GET (blocked, timed out or no connection) stays on step 1 with
`detected.unreachable`, as a 404 does with `detected.notFound`; **Add the
endpoints by hand** (`byHand`) opens REST setup with a warning: a generic
message for no answer (`detected.restUnreachable`), the server's detail only for
a blocked request (`detected.restBlocked`), and `detected.restNotFound` after a
404. An introspection 400 with `graphql_error` (a 2xx answer with a GraphQL
`errors` list) is GraphQL with `apiError`: the message, **Try again** and the
schema upload. A 413
from the import of a URL (an answer over 5 MB, read before Onyx knows if it is
a spec) also opens REST setup, with `detected.restTooLarge`. Any other failure
(no permission, an Onyx error, a 413 for an uploaded file or a GraphQL
schema) stops detection with an error. An import
`VALIDATION_ERROR` (a spec that Onyx cannot add) stops there and shows under
the URL. The endpoints card lists the endpoints that the import skipped, and warns
on a base URL that Onyx guessed. With an upload, the spec's absolute server URL
is the base URL; a relative one resolves against the entered URL, and a spec
with no server takes the entered URL (its origin when it is the spec file's
URL), both marked as guessed. The Sign-in section shows the sign-in mode; the method, OAuth
client and header template show below the sign-in choice. Add sends `organization_fields` (the shared
key, saved in the same transaction) and opens the page with `?test=1`, which
runs `POST /admin/integrations/{id}/test` once, after the detail loads
(`backend/onyx/integrations/connection_test.py`). The toast comes from
`lib/integrations/hooks.tsx:useConnectionTest`: a key or sign-in that the
service refuses (HTTP 401) reads "{name} refused the key. Connect it
again." (or "the sign-in") with no raw answer, and the tool call marks the
connection Needs reconnect, as in chat. A 403 reads "{name} refused this
request. The key may not have permission for it." and marks nothing: the key
can lack permission for that one resource
(`backend/onyx/integrations/connection_test.py:_run_action`). The key check
before a save (`check_api_key_fields`) also refuses only on a 401. With no
sign-in, a 401 or 403 is a plain HTTP failure and marks nothing. A failed Test with no status shows its detail alone.
A shared sign-in with no organization account reads "Connect the organization
account first." with an Open Configuration action, which opens the Sign-in
section (`lib/integrations/hooks.tsx:useOpenConfiguration`, the
`IntegrationConfigurationSection` ids in `lib/integrations/utils.ts`): the
request waits until the tab shows and the section's `target(section)` ref
registers, as when Customize still loads the tab, then scrolls the section
card to the top of the page and focuses the
Sign-in section, which holds the organization account row, or the key fields of an organization
key that is not connected; an own sign-in that is missing offers
"Connect my account" as a text action, in one line; no safe call is an info
toast. A refused organization key or a
refused shared key at Add shows under the key field (`lib/fetcher.ts:isCredentialRefusal`).
An organization account in `needs_reconnect` shows Needs reconnect
(`sections/integrations/integrationLabels.ts:adminSetupState`) in the list and the header badge; the
organization account row then has one Reconnect button and no status text; a refused organization key
instead shows the reason under the key field. The Sign-in section
(`sections/integrations/IntegrationSignInSection.tsx`, shared by create,
Configuration and the personal Customize page) shows sign-in as intent: the
method (`InputSingleSelect` with descriptions and a Recommended badge), whose
account Onyx uses ("Connect As": opal `Tabs` "Each User", "Organization", "Machine to Machine",
with one line for the selected choice, only with more than one choice) and, for
OAuth, the OAuth client, each mapped to the backend fields by
`sections/integrations/signIn.ts:intentOf` and `draftOf`. A catalog own
client, a custom own client and an entered client share one client block;
their client authentication and scopes are in the Advanced section. For one key or one account
for the organization, or machine to machine, it holds the organization account
row (a plain row: the title, and "Connected" only when connected, on the left; one
Connect, Reconnect, Disconnect or Get new token on the right; the page header holds
the setup state and its reason); on create it shows the key field or "You sign in after you add
it", and its `error` prop shows a failed add as a warning in the section. The
key fields show whenever the page passes `keyValues`: on Configuration
(`sections/integrations/IntegrationConfigurationTab.tsx`), an organization API key
that is not connected, also an unsaved switch to it, is the key fields in place of the
row, and the section's Save sends the sign-in change and the key in one
`PATCH /admin/integrations/{id}` with `organization_fields`: the server checks and
connects the key in the same transaction as the sign-in change
(`server/features/integrations/admin_api.py:_connect_with_fields__no_commit`, shared with
create and `PUT .../organization-connection`), so a refused key saves nothing. A switch
to one organization key needs the key, as an add does. The `auth_unknown` probe notice shows only while no
sign-in is chosen: the check signs in to nothing, so a saved sign-in makes it stale.
`sections/integrations/signIn.ts:probeServer` holds the one 403 to forbidden
mapping that create and Configuration's check share; a new server URL drops
the old result and checks again. A stored client secret shows
masked (the view's `client_secret`). Overview names the sign-in by its
intent (`sections/integrations/integrationLabels.ts:useIntegrationLabels`,
for example "OAuth · each user signs in"). The Actions tab
(`sections/integrations/IntegrationActionsTab.tsx`) holds one settings card
(Default for New Actions and Users Can Save Always Allow) over the actions in
`sections/integrations/IntegrationActionsTable.tsx` (the table that the member
Actions tab shares, on `sections/customize/AdminTable`, opal
`SearchableTable`): ten a page, a search that counts the actions and searches
every page, a type filter (All types, Read-Only, Write, and Unknown when an
action has no read-only hint) that starts again on page 1 and clears the
selection, a reload icon at the end of the search bar, and multi-select rows. Each row shows a read-only or
write badge and a `PolicyToggle` with its effective value; `PolicyToggle`
takes the API values `allow|auto|ask|blocked`
(`lib/integrations/utils.ts:stricterPolicy` holds their order). Each choice
has a tooltip that says what it does; on a phone the choices show only their
icons. Every control on the tab saves at once, as the Always Allow switch
does: a policy change (the default, a row, or Set Permission and Use
defaults on the selected rows) sends only the values that differ from the
saved ones in one `PUT /admin/integrations/{id}/actions`. Saves run one at a
time in order; the new value shows while it saves, a save locks only its own
rows, a save that works shows no toast, and a failed save shows an error toast
and puts those rows back. The header checkbox selects
every action. The tab has no Save button and no unsaved changes. An MCP server with an own sign-in and no
actions yet shows "Connect your account to see its actions." with Connect my
account (`lib/integrations/hooks.tsx:useMyAccountConnection`; the page header's primary toggle reads its `account`). The admin page header has the trash, Test connection and that toggle, with no gear, and Needs setup as the badge beside the title.

**Member flow.** `web/src/sections/customize/` (the three tabs, in the
Customize window's sidebar, `CustomizeSidebarContent`) and `web/src/sections/plugins/MemberPluginDetailPage.tsx`
read only member endpoints: the user's skills
(`GET /plugins`, as the Skills page) and `GET /integrations`.
`lib/plugins/directory.ts:memberPluginEntries` makes one plugin of each custom
skill (a custom skill's id is its plugin id) and of each built-in plugin
(`lib/plugins/directory.ts:panelPluginSkills`). `GET /plugins` also lists
uploaded plugins: each row has `kind` (`skill` or `plugin`) and
`available_count` of `needed_count` integrations. A `kind: plugin` row and
`GET /plugins/{id}` add `plugin`: the skills, the plugin.json fields and the
needs with their state for the user ([[skills#plugin-upload]]). The plugin page's Overview shows "N of M
integrations available" (the list row shows the description); a `kind: plugin` page reads `GET /plugins/{id}`
(`lib/plugins/hooks.ts:usePluginDetail`) for its Skills, Integrations and Hooks tabs
(the Hooks tab and the upload preview list the hook entries with
`sections/plugins/PluginHookList.tsx`; the upload preview and the entry
dialog of the marketplace confirm step list a bundle's warnings, what Onyx
skips, as plain muted lines with `PluginWarningList` under a
`PreviewSection` heading, both in `sections/plugins/`)
and does not redirect to the skill page. A skill row sets
`?skill=<path>`, and the same `CustomizeDetailLayout` shows that skill's
SKILL.md and supporting files (`GET /plugins/{id}/preview?path=`, each file
through `GET /plugins/{id}/file`) under a back link to its plugin, in both panels. The admin skills table leaves out
`kind: plugin` rows, and the skill page redirects a `kind: plugin` id here
(`/admin/skills/<id>` to `/admin/plugins/<id>`). `sections/plugins/PluginNeedList.tsx`
shows each integration that a plugin needs, one row for each integration or
for each catalog entry that no integration serves
(`integrations/plugin_needs.py:member_need_views`; an integration from the
catalog such as Google Workspace has many servers and one sign-in; when
several integrations from one entry serve a need, the need joins the one
closest to usable; `lib/plugins/needs.ts:needKey` is `integration:<id>`,
`catalog:<key>`, or `need:${JSON.stringify([name, url])}` for a need that
neither serves), with the same state words
as every surface: `lib/plugins/needs.ts:liveNeedAccess` reads the state of the
matched integration from `GET /integrations`, so a row follows a connect at
once. The server sends each view's member state, reason and `can_set_up`; a
need on a product that is off in its integration is the reason product_off on
that integration's row. An integration with the product on wins over one with
the product off, unless the one with the product off is closer to usable: the
member access state ranks first, then visibility. So a usable integration with
the product off wins over a visible integration with the product on that the
user cannot use
(`backend/tests/unit/onyx/integrations/test_plugin_need_views.py:test_a_usable_integration_with_the_product_off_wins_over_one_without_access`). A match on an integration that the user cannot see
(`MemberIntegration.listed` false) keeps the need's own name and no
`integration_id`, with the reason no_access. Such a need is unmet: `plugin_needs._need_met` drives
`available_count` and `unavailable_need_names`; "used by" counts off products
(`with_plugin_users` calls `need_server_keys(..., off_products=True)`), but hook
matching does not. Each row has the one member control, or for a server
that no integration or catalog entry serves, Set up (the prefilled add form) or the reason line.
A product_off row offers a user who can set it up Set up, which opens the
integration's Configuration tab. On the plugin page's Integrations tab
(`openRows`), a click on a row opens its integration in the
panel (`usePanel`): on Admin, the admin detail page of an integration that the
viewer can set up (`can_set_up`); on Customize, the member page of an
integration in the member list. Other rows, and every row in the turn-on
dialog, are passive. The opal `Table` does
not open a row on a click on a control in it (the `ROW_CONTROLS` selector) or
on content that the control portals out. The add form
opened from a need (`start.kind: "prefill"`) shows
`sections/integrations/UseExistingSuggestion.tsx` when an integration the user
manages has the same brand logo as the server
(`sections/integrations/integrationLogo.ts:serverBrandLogo`, host then name); "Use <name>" links the
need's URL to it (`PUT /admin/integrations/{id}/server-urls`, stored in
`integration.extra_server_urls`). On any MCP add, `sections/integrations/CatalogSuggestion.tsx`
links to the catalog setup when the URL (origin, path and query; no trailing slash or fragment; the path and query keep their case) is a
catalog product URL; the frontend does this match on the product URLs only. `plugin_needs.need_views` matches on
`integrations/integration_catalog.py:server_identity`, which wraps
`utils/url.py:mcp_server_match_key` (the normalized URL without the fragment
or the `client` parameter; other query parameters stay, sorted) and gives a
catalog product's URL and former URLs one key, against the URL of each MCP server that is on (`MemberIntegration.mcp_servers`, `exclude=True`) and every integration's
linked URLs. Each `GET /plugins` row carries `integration_ids` (the matched
integrations), which the integration page reads for "Used by N plugins";
the admin Overview tab lists the linked URLs
(`sections/integrations/LinkedServerUrls.tsx`, from `AdminIntegrationDetail.extra_server_urls`;
`MemberIntegration.extra_server_urls` is `exclude=True`, for server-side matching only), with remove. `lib/plugins/directory.ts:memberPluginEntries` gives each plugin its install state
(`PUT /plugins/{id}/enabled` through `lib/skills/hooks.tsx:usePluginEnablement`); Add is never blocked by an app that is
not connected: when the response leaves a supported need not connected,
`sections/modals/plugins/PluginTurnOnModal.tsx` lists the needs that were
not met at the add, each with the control of `sections/plugins/PluginNeedList.tsx`
(Connect; or Set up, or the reason, for a need that the member cannot
connect). A catalog entry that the user may set up as their own
(`can_set_up_personally`, as From Onyx reads it) reads Not connected with
Connect, which opens its setup in Customize and creates the user's own
integration (`lib/integrations/utils.ts:canSetUpCatalogEntry`).
The plugin page lists all the needs of the plugin in the same list. Each integration row carries `access`; its
`installation_policy` is the user's own setting (group settings and user
grants included).
`sections/plugins/IntegrationConnectModal.tsx` shows the
status of each integration and its action; the API key form
(`web/src/sections/plugins/IntegrationCredentialsModal.tsx`) renders `CredentialFieldInputs` from `credential_fields`
and calls `PUT /integrations/{id}/connection`; Disconnect is `DELETE` on the same path
(`PUT /integrations/{id}/enabled` with Off is the same Disconnect).
`web/src/sections/customize/MemberActionsTab.tsx` reads and writes `/action-policies/integration/{id}`.

**Required gate.** `sections/integrations/RequiredIntegrationGate.tsx` wraps the app
in `app/app/layout.tsx` and `app/nrf/layout.tsx` (the Chrome
extension new tab and side panel). It shows a page in place of the app, which is not rendered then, so
a dialog of the gate centers on the screen. It shows while any integration has
`access.required` and `access.state` `not_connected`. An integration only an
admin can fix (`not_available`) never blocks.
Each row reuses `IntegrationConnectButton` and shows the reason line of its
member state. A row
stays after it connects (`access.state` is `connected`), and a count shows how many
rows are connected. A row that stops being required with no connection leaves the
gate. Continue opens when no row needs a sign-in. No user has a way past the
gate, an admin included: a failed or cancelled connect attempt leaves it in place. An admin
gets a link to `/admin/integrations`; the admin layout does not mount the gate, so an admin
can always change the setting. The gate renders nothing for
an anonymous user, until the first `GET /integrations` succeeds (a failed refresh
keeps the last list), and on an OAuth callback path
(`lib/oauth/desktopCallback.ts:isOAuthCallbackPath`), so a sign-in can finish.
`lib/oauth/launch.ts:launchOAuth` cancels an attempt when this page has focus and the
sign-in tab is closed (checked on focus and every second), so the Connect button resets.
The gate is UI only: the chat API does not check Required integrations.

**Member OAuth.** `lib/integrations/connect.ts:connectWithOAuth` calls
`POST /integrations/{id}/oauth/start` (`organization: false`, the page as
`return_path`; the admin Configuration tab passes `organization: true`) through `lib/oauth/launch.ts:launchOAuth`: a new tab on the
web, the system browser in the desktop app. When the browser blocks the tab,
it loads the provider in the same tab. Each redirect URI
(`/oauth-config/callback` for
manual clients, `/mcp/oauth/callback` for MCP) renders
`sections/oauth/IntegrationOAuthCallback.tsx`.
It posts the response parameters (`state`, `code`, `iss`, and `error` with
`error_description`) to `POST /integrations/oauth/callback`, reports to the
waiting tab, and goes to `return_path` (a path of this app) or
`/app/customize/integrations`. A provider error also goes to the backend, which
checks the issuer before it maps the provider error to plain words. A provider error with
no `state` shows only the generic cancelled text.

**Default Chat at turn time.** Chat reads no tool preference row.
`integrations/chat_tools.py:build_integration_chat_tools` gives the default
assistant each integration that is on for the user
(`db/integration_access.py:load_user_integration_states`), with the settings
of its persona 0 link. A custom agent uses each integration of its links that
the user has access to, whatever the user's on/off choice. The plugin of a
link gives no access; its id only names the integration
([[mcp-and-custom-tools#access-grants-default-chat-only]]).
`PATCH /tool/{id}/preferences` sets the user's on/off choice on the
integration of the custom tool (`server/features/tool/api.py:update_tool_user_preferences`):
On is Connect (an individual sign-in must be connected), and Off saves only
the choice and keeps the user's sign-in. Disconnect has two routes,
`DELETE /integrations/{id}/connection` and `PUT /integrations/{id}/enabled`
with Off: each turns the integration off for the user and deletes the user's
connection of an individual sign-in (`integrations/access.py:set_member_on__no_commit`).
Each of the three refuses Off for a Required one
(`integrations/access.py:refuse_off_while_required`). The member routes send that choice as
`access.user_enabled`, and `GET /integrations/agents/0` lists only the
integrations that are on. On the web,
`lib/tools/chat.ts:effectiveChatPreference` names a built-in tool of the agent,
else a saved integration action (`tool_options.preferred` with `type: "action"`
and `action_id`) whose integration is on. The web has no control that sets an action preference; it
keeps one that another client saved, and pinning a built-in tool releases it.

**Tool options of an existing chat.** The server owns them.
`lib/tools/hooks.ts:useToolConfiguration` reads them from the chat-session detail
(`tool_options`, held in the chat session store). The composer keeps built-in
tool states by tool id, and every integration of the agent is on. The
integrations are the agent's (`lib/integrations/hooks.tsx:useAgentIntegrationIds`):
`GET /integrations/agents/{id}`
(`integrations/access.py:agent_integration_ids_for_user`) returns the integrations that
chat tool construction reads (`integrations/policy.py:agent_link_settings_by_integration`). A failed read
leaves the list null, not empty, so the composer never sends an allow-list
that leaves out every integration. The agent viewer passes its own agent id,
and the composer reads that agent's integrations. The web neither reads nor
writes `disabled_integration_ids`; only the mobile app uses it. A chat whose
saved `allowed` leaves an integration out (saved by the old per-chat switch)
gets it back on the next save or send. When a built-in tool is off, `allowed`
names each built-in tool that is on and every integration of the agent
(`{type: "integration", integration_id}`), because the server leaves out each
integration that the list does not name.
`sections/plugins/IntegrationConnectPrompt.tsx` is the chat connect prompt. It
reads the integration statuses again when the user opens it. The chat surfaces
(the prompt, the connect and tool sign-in cards) read an integration through
`withChatAccess` (`web/src/lib/integrations/chat.ts`): the server list
already applies the user's on/off choice (only the default agent follows it),
so in a chat a working sign-in is connected and any other one is not connected. A tool sign-in
card (`web/src/lib/timeline/chat/message/messageComponents/CustomToolAuthCard.tsx`) also reads them again; a turn does not.
The card names the call's integration. A tool step's title names it too
("Executed get_me in GitHub"). Both resolve the integration through `useToolIntegration`
(`web/src/lib/integrations/hooks.tsx`): from the call's integration ID, which
each result of an integration tool carries, else the tool list. A tool's
qualified name is no source, since saved chats hold names with other IDs. An MCP tool's step shows the tool's output without the
`tool_result` or `error` object the backend sends it in.

When a signed-in user changes tools or filters in an existing chat, the store
keeps the change as an unconfirmed edit, and the chat's save loop PATCHes
`/api/chat/chat-session/{id}/tool-options` at once with only the changed
part: `allowed` and `preferred`, or `internal_search_filters`. One request runs
at a time per chat; later edits go out together in the next one. The server
merges the fields that the body sets. The response is the stored options, or
null for a chat that stores no content, whose only copy stays in the tab. A
chat load that started before a save was confirmed does not replace the saved
copy. `flushToolOptions` resolves when the chat's save loop ends, so a caller
can wait for the saved choice. A send that creates a chat hands its
configuration to that chat's composer, which saves it. Session storage keeps
only the configuration of a chat that does not exist yet.

---

## Contracts and traps

1. `default-chat-is-persona-tool` **Default Chat for an integration is its
   company install setting** (`integration.installation_policy`). Built-in
   tools are `Persona__Tool` rows on the default assistant. The
   `/admin/tool/custom` aliases map `default_chat_enabled` to REQUIRED
   (`server/features/tool/api.py:_set_default_chat`).
2. `default-chat-full-admin-only` **Only `FULL_ADMIN_PANEL_ACCESS` changes the
   built-in tools of Default Chat.**
   `server/features/tool/api.py:_check_default_chat_permission` and the
   `/admin/default-assistant` routes enforce it. An omitted
   `default_chat_enabled` leaves the selection unchanged. Integrations reach
   Default Chat another way: an organization-wide action manager sets an
   install setting of Available or Required, for the company or a group
   (`PUT /admin/integrations/{id}/availability`), and each user's on/off
   choice applies.
3. `default-assistant-lock` **Built-in tool writes follow the default-assistant
   lock rule.** [[agents-personas]] owns that rule. On the web,
   `web/src/lib/agents/hooks.ts:enqueueDefaultAssistantSave` orders saves from
   every hook instance.
4. `missing-preference-means-enabled` **A missing preference row means
   enabled.** Both preference tables default to true. Preferences apply only to
   Default Chat; custom agents ignore them.
   `server/features/tool/api.py:update_tool_user_preferences` sets the
   user's choice on the integration of the custom tool
   (`user_integration_preference`).
5. `openapi-enabled-default-chat-only` **OpenAPI tools use `Tool.enabled` only
   for Default Chat.** `server/features/tool/models.py:CustomToolCreate`
   rejects `enabled=false`. A row stored with `enabled=false`
   stays off in Default Chat (the upgrade leaves it out of the persona 0
   plugin links) but works on custom agents. Selecting it for Default Chat sets it to true
   (`backend/onyx/db/persona.py:_attach_default_chat_tools__no_commit`). MCP
   and built-in tools stay attached when disabled, and construction skips them.
6. `discovery-does-not-select` **Tool discovery never selects tools.**
   A refresh (`backend/onyx/integrations/service.py:refresh_actions__no_commit`,
   or the one from chat each `MCP_ACTIONS_REFRESH_INTERVAL_S`,
   `backend/onyx/integrations/service.py:refresh_mcp_actions_in_background`)
   never writes `Persona__Tool` or agent settings. A new action follows the
   admin default row and the agent's `default` setting.
7. `no-workspace-enable-from-url` **A URL never turns an integration on.**
   The admin access write (`PUT /admin/integrations/{id}/availability`,
   from the Access column select and the Configuration tab's Access section) changes who
   can use the integration. A member's sign-in and the member's switch turn
   it on or off for that member. A query flag alone must never enable tools
   for the whole workspace.
8. `connection-status-is-credential-state` **`connection_status` is credential
   state, not a UI decision.** It is `not_connected`, `connected` or
   `reauth_required`, and null only without a user. Whether Connect shows
   comes from the member state (`access.state`); whether it signs in comes
   from `web/src/lib/integrations/connect.ts:connectStep`.
   An integration with one organization account has no member flow.
9. `member-directory-no-admin-endpoints` **The member directory must not call
   admin endpoints.** A scoped manager or a member cannot read them. The only
   admin route on the page is a write: the add dialog's
   `POST /admin/integrations`, shown only with manage:actions. The edits of
   the user's own private integration (the name, server URL and description
   on Overview, the sign-in and transport on Configuration) use
   `PATCH /integrations/{id}`.
10. `old-admin-routes-redirect` **Old admin plugin URLs only redirect.**
    `redirects()` in `web/next.config.js` sends `/admin/mcp-actions*`,
    `/admin/openapi-actions`, `/admin/craft/apps` and
    `/admin/plugins/{mcp,openapi,external-app}/[id]` to `/admin/integrations`.
    `/admin/plugins` itself is the admin Plugins page now.
    A server, tool or app id is not an integration id, so they go to the list,
    not a detail. New links go to `/admin/integrations`.
11. `action-policies-mcp-and-craft` **Action policies apply to the sandbox proxy and to MCP
    and OpenAPI tools in Chat.** The Allow, Ask and Blocked
    settings in the plugin editors go to the sandbox proxy
    ([[sandbox-egress-proxy]]) and to the chat approval gate
    ([[mcp-and-custom-tools#chat-approval-needs-waiting-client]]).
    `integrations/chat_tools.py:build_integration_chat_tools` gives each
    integration tool, REST and GraphQL too, the approval scope of an Ask action and
    leaves out a Blocked action. The Actions tab
    (`web/src/sections/integrations/IntegrationActionsTab.tsx`) shows the
    policies and the "Users Can Save Always Allow" switch, which saves
    `users_can_save_always_allow` at once. The member Actions tab
    (`sections/customize/MemberActionsTab.tsx`) shows the policy of each
    action to members, who can set Ask or Blocked on any action the admin
    does not block. `users_can_save_always_allow` only controls whether an
    Ask action can be set to Allow, and whether the chat's Auto mode can
    decide an admin Ask. It reads and writes
    `/action-policies/integration/{id}` (`server/features/integrations/api.py`),
    which checks plugin visibility. Task choices cover the integrations that
    the user has on (`integrations/craft.py:list_task_integration_views`).
    The admin and member Actions tabs render
    `sections/integrations/IntegrationActionsTable.tsx`:
    search, the read or write type filter and badges, and a description
    hidden when it only repeats the name (the search still matches it).
12. `index-kind-has-no-actions` **An `index` integration only signs users
    in.** `IntegrationKind.INDEX` (shape `index_only`) has a manual OAuth
    client and no MCP server, tool or API app (`ck_integration_kind_row`). A
    personal index template reads the source with each user's token from
    it. Only an organization-wide action manager creates one, with
    individual OAuth (`integrations/service.py:_validate_index_only_sign_in`).
    Chat, connect cards, Craft and the agent catalog leave it out
    (`integrations/policy.py:linked_integrations`,
    `integrations/chat_tools.py`, `integrations/craft.py:_has_chat_tools`);
    `integrations/registry.py` has no handler for it. Sign-in and refresh take the
    non-MCP manual path (`integrations/oauth.py:_complete_manual`). A
    source preset (`integrations/index_presets.py`, Notion today) fills the
    OAuth client fields that a create with `config.source` leaves out;
    `GET /admin/integrations/index-presets` lists the presets.

---

## Dependencies

- [[mcp-and-custom-tools]]: every plugin API this UI calls.
- [[agents-personas]]: the default assistant and `/admin/default-assistant`.
- [[chat-preferences]]: Admin > Chat Preferences edits the same selection.
  Both use `web/src/lib/agents/hooks.ts:useDefaultAssistantConfiguration` and
  write through `PATCH /admin/default-assistant/tools`.
- [[chat-frontend]]: hosts the Actions menu and the credentials prompt.
- [[sandbox-egress-proxy]]: the meaning of the approval settings in the same UI.
- [[auth-and-identity]]: OpenAPI per-tool OAuth status for member connections.

---

## Recipes

- `integration-kind-form` **An add form for a new integration kind.** Add the
  shape to `IntegrationShape` in `web/src/lib/integrations/types.ts`, its
  `config` to `IntegrationConfig`, and a branch in
  `web/src/sections/integrations/AddIntegrationForm.tsx:config`. Add its label under
  `admin.integrations.shape` in all nine locales, and its icon to
  `INTEGRATION_SHAPE_ICONS` in `web/src/sections/integrations/integrationLabels.ts`.
- `mcp-auth-type-ui` **The UI for a new MCP auth type.** Add the admin sign-in
  fields in `web/src/sections/integrations/signIn.ts`, the method to
  `connectStep` in `web/src/lib/integrations/connect.ts`, and a branch in
  `web/src/lib/integrations/hooks.tsx:useIntegrationConnect`.
- `investigate-missing-default-chat-tool` **Investigate "a plugin is on, but its
  tool is missing in Default Chat".** Check, in order: the tool has a
  `Persona__Tool` row on the default assistant
  ([[#default-chat-is-persona-tool]]); a tool that the remote server added
  later is not selected ([[#discovery-does-not-select]]); the user has a
  preference row that turns it off ([[#missing-preference-means-enabled]]).

---

## Verification

- Web unit tests sit next to the code in `web/src/sections/plugins/`,
  `web/src/sections/actions/` and `web/src/lib/plugins/`.
- Backend: `backend/tests/external_dependency_unit/integrations/test_integrations_api.py`,
  `backend/tests/external_dependency_unit/integrations/test_integration_access_api.py`
  and `backend/tests/integration/tests/integrations/test_integrations_api.py`.
- Playwright: `web/tests/e2e/mcp/`: the default agent, connecting from a
  plugin page and from the chat prompt (API key and OAuth), plugin access, and
  Always allow (`web/tests/e2e/mcp/mcp_tool_approval.spec.ts`).
  `web/tests/e2e/integrations/` covers custom API apps against a local mock
  upstream (`web/tests/e2e/utils/apiAppUpstream.ts`): the add flow from a spec
  URL, a YAML upload and GraphQL introspection, a catalog app's member
  sign-in, and Allow and Ask actions in chat with the member's key
  (`web/tests/e2e/integrations/api_app_chat.spec.ts`).
