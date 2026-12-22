# Skills

> Agent Skills: instruction bundles that chat agents list and read (custom
> skills and the chat built-ins, of which the ones that need the sandbox are
> only on a deployment with chat VMs). This component
> owns skill sharing, installation policy, the per-user write limit, the files a
> chat VM loads, and the chat skill tools.

**Verified against:** `73e0ae3c31` (2026-10-28)
**Edition:** CE. Group shares need the EE group tables.

---

## User experience

- **A user** opens Customize → Skills (`/app/customize/skills`,
  `sections/customize/CustomizeSkillsPage.tsx`; Craft is not needed, and
  `/craft/v1/skills*` redirect here with their query). The sections are
  Your skills (what is on for the user: Required, On by default, added, the
  built-ins that chat offers, and what the user created, on or off, by
  ownership: an author's off library skill stays here), From your
  organization (the Organization library and what others shared with the
  user, not added), From your marketplaces (company and personal
  marketplaces, not added; each row names its marketplace) and From
  Onyx (`lib/customize/placement.ts:placeItem`, over the rows of
  `lib/customize/skills.ts:listSkills`; the built-ins come from
  `GET /api/plugins/chat-skills`: deep-research
  on every deployment, the ones that need the sandbox only on a deployment
  with chat VMs). The skills of the user's plugins are not rows: a search
  finds them as "Part of {plugin}". Each row carries its shown name (`useSkillName`, so the
  pptx built-in is Presentations and artifact is Published artifacts), which the list sorts,
  searches and renders (`sections/customize/CustomizeList.tsx:CustomizeCatalog`,
  [[plugins]]). The row line names the source and the states that matter
  (Required, Always on, Shared, Off, Waiting for review, Has errors). A skill
  that is off and cannot be turned on (its current version has errors) shows
  with no control; its page has the Has errors badge. Customize leaves out only what an
  organization-wide manager sees but was not given (`member_visible` false):
  the catalogs, and the skill and plugin pages, which then say "not
  available". The skill page takes its title badge and Enable or Disable
  from the same state. A built-in in the plugin layout
  (`BuiltInSkillDefinition.is_plugin`: deep-research) is a plugin in the
  list (`kind` "plugin", with its skills): the Plugins tab and the admin
  table list it, in the catalog under Your plugins as Always on
  (`lib/plugins/directory.ts:panelPluginSkills`), its skills are
  not rows here (a search finds them as Part of it), and its plugin page is read-only, with no Enable,
  Disable, share, upload or versions. `GET /api/plugins/{id}/preview?path=`
  reads only the skill folders that the built-in lists. A member's panel leaves out
  a built-in plugin that is not available. A search that matches skills
  of plugins the user has not enabled points to Plugins with the query
  (`?q=`). The Customize sidebar is navigation only. Add has Upload skill and Create a
  skill. Both are subpages under a Skills > Create breadcrumb
  (`sections/customize/CustomizePanel.tsx:CreatePage`, through
  `sections/customize/SkillCreatePages.tsx`): `/app/customize/skills/new`
  is the editor, and `?upload=` the upload form
  (`CreateSkillForm`), whose Continue opens the editor with `?draft=`. Every
  subpage is a `CustomizePanel` with a trail of `Crumb`s back to the pages
  above it, or for a page under Plugins the header's `back` link to its parent page
  (`sections/customize/useListCrumb.ts:useListBack`, guarded in `sections/customize/CustomizePanel.tsx`); the editor's `canLeave` makes a click on either with unsaved
  changes ask first. GitHub skills come in through a
  marketplace ([[#github-marketplaces]]). A custom skill
  opens at `/app/customize/skills/[id]` as a subpage (the `skills/(list)`
  layout keeps `CustomizeSkillsPage` mounted, and it renders the catalog or a
  subpage from the path, so search and data stay). A multi-skill plugin has no row: each skill of an enabled
  plugin is a card that shows the plugin's name as a note
  (`lib/customize/skills.ts:listSkills` builds the `SkillListItem`s), and
  opens under Plugins at `/app/customize/plugins/[id]?skill=<path>`
  (`lib/customize/paths.ts:pluginSkillHref`, `MemberPluginDetailPage`), with
  Enable plugin and Disable plugin; a built-in opens its own read-only
  page (Source and Status facts, its SKILL.md and supporting files on
  Contents) under its display
  name (`lib/customize/hooks.ts:useSkillName`). A custom
  skill's icon is a themed glyph picked from its name and description
  (`sections/customize/skillIcon.tsx`). The Admin Panel lists custom skills
  only.
- **In chat**, the agent creates a skill and changes the skills that the user
  may edit (Architecture: Chat authoring). Each change shows as a file card
  (`web/src/lib/timeline/chat/renderers/sandbox/ApplyPatchToolRenderer.tsx`)
  that names the skill and links to its page. The message refreshes the
  skill lists (`lib/skills/hooks.tsx:useRefreshSavedSkills`, fed by the packet
  processor's `savedSkillIds`), also while the run card folds the step
  away. A skill list or read, and a
  `skill_files` call, streams its result text, and its step
  (`web/src/lib/timeline/chat/renderers/skill/SkillToolRenderer.tsx`) opens
  to what it listed or the file it read. A failed call opens to nothing.
- **Built-in skills** are on for every user while their availability gate is
  on (Deep research needs Deep Research in Chat Preferences, and `artifact`
  needs Artifacts on the admin page `/admin/artifacts`; its checker
  `skills/builtin/artifact/scripts/check_page.js` must accept the library
  addresses that the page frame loads, which
  `web/lib/shared/tests/widgets/hostedPageChecker.test.ts` holds it to). A custom skill written for an app is an
  ordinary custom skill: it loads before the user connects the app.
- **Authoring.** A user writes a skill in the browser editor, or uploads a
  `.zip` or a single SKILL.md. The owner shares with users or groups as
  viewer or editor, publishes to the organization, or transfers ownership.
- **GitHub marketplaces.** A user adds a GitHub repository with a
  `.claude-plugin/marketplace.json` as a marketplace ([[#github-marketplaces]]).
  Each entry becomes one plugin, and "Sync now" brings the repository's
  changes. A personal marketplace belongs to the user who adds it. A company
  marketplace needs organization-wide `MANAGE_PLUGINS` on the user and on the
  token (`server/features/skill/marketplace_api.py:_is_manager`), and the organization
  sees its plugins as it sees published ones, under the marketplace default.
  A synced plugin's content changes only in GitHub. A company plugin's sharing
  and install settings change in Onyx; a personal one has neither. On the web, the Plugins tab Add menu
  (`sections/customize/AddSkillMenu.tsx`) has Add marketplace
  (`sections/marketplaces/AddMarketplaceForm.tsx`: source, then a confirm
  step with the resolved source and a table of the entries,
  `sections/marketplaces/MarketplacePreview.tsx`, with a search and a status
  filter. A row shows what the entry installs and one status badge; a
  `CHECKED_DURING_SYNC` entry shows what the marketplace file says about it. A
  row with skills, needed integrations, another repository or warnings opens
  its details in `MarketplacePreviewEntryModal`, in the same folder). On the
  Customize tab the marketplaces are subpages
  (`sections/marketplaces/MarketplacesPages.tsx`), opened by Manage
  marketplaces in the Plugins Add menu (**Manage** in the Plugins
  header opens `/admin/plugins` for an admin) and routed by the `marketplaces` search parameter
  (`lib/customize/paths.ts:marketplacesHref`): empty is the list, `new` the
  add form (`AddMarketplaceForm` in a `CreatePage`), an id one marketplace
  (Overview and Entries tabs; the Entries tab is a table,
  `sections/marketplaces/MarketplaceEntries.tsx`, with a search and a status filter; an entry
  that became a plugin opens it). With no marketplace, the list is an empty
  state on Customize. The list sits under the trail Plugins, and
  the add form and a marketplace under Plugins › Marketplaces. After an add the page shows the new
  marketplace. Admin Panel → Plugins uses the same subpages at
  `/admin/plugins?marketplaces=`, with the same button in its header, which
  always shows there: the admin list also has the sources that no one adds
  (Organization library, Made by members, Onyx library; `pluginCounts` on
  `MarketplacesTable`, the panel's plugins by marketplace filter value from
  `lib/customize/sources.ts:originCounts`). A click on one of those rows, or
  View in Plugins in a row menu, opens the Plugins table on that marketplace
  (`lib/customize/sources.ts:originFilterValue`, the value of the table's
  marketplace filter); a row has neither when the table lists no plugin of
  it, which a GitHub marketplace's own count does not tell. The Default Access
  column shows a company marketplace's default and the Organization library's,
  which an organization-wide plugin manager sets from that row's menu
  (`PUT /plugins/organization-library/default-access`, no Required; read
  through `lib/skills/hooks.tsx:useAnnouncedOrganizationLibraryDefault`, which
  shows a failed load with a retry). In the
  admin panel the add form starts at Company for such a manager. The page holds the one `useMarketplaces`
  subscription and passes it down, because each subscription refreshes the
  skill lists on a sync change. The table has failed syncs above it with the
  error (the Sync cell shows only the state), a row menu
  (`sections/marketplaces/MarketplacesTable.tsx:useMarketplaceActions`: Sync now, Default Access,
  Replace login, which asks to confirm and names the current login when it
  is another user, and Delete, the trash, whose confirmation names the
  plugins it deletes; Sync now and Replace login only with create:plugins).
  Members see
  company marketplaces read-only (`can_manage` false: no row menu, no Sync
  now). The confirm step asks for the type before the entries. Its table
  starts on the entries that the sync adds, which the heading counts; the
  status filter shows the others, and all entries when the sync adds none. On the Plugins tab
  (`lib/plugins/directory.ts`, `lib/customize/plugins.ts`) a synced plugin
  that the user has not enabled is in From your marketplaces, with its
  repository on the row (`lib/customize/placement.ts:placeItem`).
  The plugin page
  names its marketplace as its Source fact
  (`sections/skills/useSkillAudience.ts`); its title continues the trail
  Plugins. For `content_locked` the web offers no
  content change: no Edit on the skill page, no restore or publish on the
  versions tab, and no organization access or ownership transfer in the share
  dialog (`lib/skills/sharing.ts:canChangeOrganizationAccess`); each says
  why. `can_delete` is false for a synced plugin.
- **Plugin upload.** A user uploads a Claude Code or Codex plugin zip
  ([[#plugin-upload]]). `POST /plugins/upload/inspect` shows the skills, the
  MCP servers the plugin needs with their state for the user, the parts Onyx
  does not use, and the save target, or that the files and skill folders
  equal the current version (`db/plugin.py:unchanged_current_version`, the check of a save).
  `POST /plugins/upload` saves it. On the
  web, Add > Upload plugin on the Plugins tab of Customize opens
  `web/src/sections/plugins/UploadPluginForm.tsx`; a zip with no
  plugin.json (`lib/plugins/upload.ts:pluginUploadKind`) goes on to the skill
  flow. Upload New Version on a plugin page
  (`sections/plugins/MemberPluginDetailPage.tsx`) opens the same form at
  `?upload=` with `pluginId`, under a back link to the plugin, and takes plugin zips only: the form refuses a skill zip, and
  the server refuses a SKILL.md or a zip with no plugin.json. A dropped folder is zipped in the browser when it has SKILL.md or a
  plugin.json at its top level (`lib/skills/bundleUpload.ts:prepareSkillBundleUpload`
  with `allowPlugin`).
- **Admins** set the installation policy of a custom skill: available (the user
  opts in), on by default (on until the user opts out), required (on,
  and the user cannot turn it off), or not available (hidden). With no own
  setting ("Default access" in the UI) the skill follows the Organization
  library default; an own `AVAILABLE` overrides a stricter default. This needs
  organization-wide `MANAGE_PLUGINS`, which only admins hold today. The share
  and bulk dialogs offer Not available only for a published skill, one that the
  save publishes, or a skill that has it now
  (`lib/skills/sharing.ts:companyPolicyLevels`): a private skill reaches only
  grants, which get at least available. When a published or publishing skill
  resolves to Not available (`hiddenFromOrganization`), the organization scope
  card says it is hidden from the organization. A publish resolves
  "Default access" against the Organization library default
  (`GET /plugins/organization-library/default-access`), not the "My uploads"
  default of the private skill. Until that default loads, a manager's publish
  with no own setting shows a loading state and cannot save; a failed load
  shows an error with a retry. The bulk dialog counts the selected skills that
  stay hidden after its publish; a private skill with no own setting uses the
  library default (`hiddenAfterBulkPublish`). Its publish warning shows the
  count only when no selected skill needs review. A group
  setting (`SkillShareRequest.group_settings`, also on a group with no share)
  replaces the Organization setting for that group's members. It also needs
  organization-wide `MANAGE_PLUGINS`; a group manager cannot set one. The
  share dialog uses the agent share dialog's layout, in Google Drive's
  order: the add field, the people table with the owner first, then General
  access, which is two scope cards (`ShareScopeCards`) and, for
  organization-wide holders, an Installation field (`ShareLevelField`;
  `web/src/sections/modals/ShareAccessTable.tsx`). For those holders
  each group row's access menu also holds the group's install setting, and
  the row shows it as "Install: …"
  (`web/src/sections/modals/skills/ShareSkillModal.tsx`); a group with a
  setting and no share is a "Group setting only" row, and Not available on a
  shared group removes its share. The dialog keeps one list of group
  settings; each row's share comes from the share draft
  (`web/src/lib/skills/sharing.ts:groupAccessRows`), and Save sends the
  changed settings. `PluginAccess.group_shares` is derived from `group_rows`.
  Only organization-wide
  `MANAGE_PLUGINS` deletes a skill that is required for anyone
  (`db/plugin_access.py:plugin_required_for_anyone`: a REQUIRED company setting,
  or a REQUIRED group setting for a group member who can see the plugin). The
  delete route and `SkillResponse.can_delete` share one rule
  (`db/skill.py:may_delete_skill`); the UI shows Delete from `can_delete`.
  `required_for_user` (the setting for the caller is REQUIRED, from the company
  or a group) shows the Required badge.
- **Admin skill policies** on Admin Panel → Skills, which shows whether
  or not Craft is on: Skill
  Publishing ([[#publishing-review]]), **Default Access** (the Organization
  library default for published skills with no own setting: Available,
  On by default or Not available; never Required) and **Sharing** (off:
  only organization-wide managers add user or group shares).
- **Bulk management.** **Admin Panel → Skills** and **Admin Panel → Plugins**
  ([[plugins]]) support selection of custom skills (`lib/skills/hooks.tsx:usePluginBulkSelection`, UI in `sections/skills/usePluginBulkActions.tsx`; both wrap the generic `hooks/useBulkSelection.ts` and `sections/customize/useBulkActions.tsx` that Admin → Agents also uses, and the Installation item sits in `useBulkActions`' `leadingItems`), bulk access and installation changes
  (the Installation submenu, `useInstallationMenuItem`, shared with the row
  menu), and confirmed deletion. Admins see all manageable
  custom skills. Bulk sharing adds or updates supplied individual grants;
  omitted visibility and installation settings remain unchanged. Failed items
  stay selected while they are still in the list. Admin Skills filters by exact group. Admin Plugins filters by
  status, and its search also matches group names. A search or filter
  change keeps the selected rows that stay visible. The bulk Share dialog loads users and groups only while it
  is open.
  `SkillResponse.group_summaries` lists the `plugin__user_group` rows (group,
  permission or none, setting) to a caller who may edit the skill, and to a
  scoped manager only the rows of their groups. The Overview of a skill or
  plugin shows them as a Groups fact (`sections/skills/useSkillAudience.ts`),
  and Admin Skills and Admin Plugins have a group filter built from them
  (`sections/skills/GroupFilter.tsx`).
  The Audience column shows the install setting of a published skill, else
  the owner's email (else "Only the owner") or "Shared with people or groups" from `public_permission`
  and the server's `is_personal`; share-detail arrays can be hidden, so empty
  arrays do not mean a skill is personal.
- **Skill limit notices.** A refused write of the user's own (413
  `SKILL_LIMIT_EXCEEDED`) shows the limit where the user made the change
  (`web/src/lib/skills/hooks.tsx:useSkillLimitCopy`). Bulk and import rows
  show the server's text. The admin Skills page shows
  `SkillLimitUsersBanner` (`web/src/sections/skills/`) when
  `GET /plugins/users-over-limit` lists users: the first 10, then a count.
- **Skill page.** A custom skill opens at `/app/customize/skills/[id]`
  (`sections/customize/CustomizeSkillPage.tsx`, a subpage under Skills;
  `/admin/skills/[id]` opens it in the admin panel): a header with the owner, the
  current and published versions, and the detail header: the gear (Manage in Admin, to
  `/admin/skills/[id]`, on Customize only, for whoever can open that page:
  the admin route's permission, `ADMIN_ROUTES.SKILLS.requiredPermission`;
  Contents > Edit opens the editor at `?edit=1`), the trash, Share and Enable
  or Disable (`skillToggle`); tabs
  Overview and Contents (an unknown `?tab=` opens Overview). The title badge
  (`useSkillStatusBadge`) is Has errors while the version that the user
  runs has errors, also for a required skill, else Required: with errors,
  the header has no Enable or Disable (`can_toggle` is false), and a
  user with `can_delete` deletes it with the trash. On Customize, a skill
  with `member_visible` false (a manager sees it outside its audience)
  shows the not-available page; the admin
  page manages it with no install state. For owners and
  editors, Contents holds the versions: a picker (number, Current and status
  badges, among them Not approved, author and date) opens `?tab=contents&version=<id>`, and Publish
  update sits beside it on the current version, or a note when publishing is off or the user cannot publish, and a note names the version that waits for admin review, or the version an admin did not approve with the admin's reason. An older version shows
  read-only, from `GET /plugins/{id}/versions/{version_id}`, with no Edit,
  under a bar with Restore and Back to current. Restore, publish and the
  version labels come from `sections/skills/useSkillVersionActions.tsx`,
  shared with the plugin page's Versions tab. The download button
  gets that version's stored ZIP from `GET /plugins/{id}/versions/{version_id}/bundle`.
  Anyone who can view the skill (`db/skill.py:fetch_skill`, as the detail
  route) reads versions: the list (`user_runs` marks the version the caller
  runs), a version's preview, its files and its ZIP
  (`server/features/skill/api.py:_visible_plugin`). An editor reads every
  version. Anyone else always reads the version they run, also when it waits
  for review or was denied, and reads the earlier versions except those whose
  newest review request waits or was denied. Any other version is not found
  (`db/plugin.py:viewer_reads_version`). Restore, publish,
  `/changes` and `/activity` stay with owners, editors and plugin managers. Contents
  (`web/src/sections/customize/SkillContentsTab.tsx`) shows the files as a folder tree (Opal
  `FileTree`, shared with the memory window: the top-level SKILL.md first, then folders, then
  files by name) in a resizable `SplitCard` that takes the height left on the page (`CustomizePanel` `fill`, at least 24rem, below which the page scrolls),
  beside a viewer that scrolls on its own (`web/src/sections/customize/SkillBundleEditor.tsx`); Edit, or `?edit=1`,
  edits SKILL.md as text (frontmatter `name` and `description`, then the
  instructions) and stages added and removed files. Save Version sends a PATCH,
  then each upload, then each removal, each with the version the step before
  made as `base_version_id`, so one save can make several versions. The first
  base is the version the edit started from, so a newer save by someone else
  is refused (stale notice with Reload). A finished step leaves the staged
  list, so Save retries only the rest. A selected supporting file shows its
  text (`sections/customize/SkillFileView.tsx`): for an owner or editor, a
  saved file from `/plugins/{id}/versions/{version_id}/file` (the version on
  show); for anyone else, from `GET /plugins/{id}/file?path=` (the file of the
  built-in or of the version the user runs; the route reads the file store
  after it closes its database session); and an added file read in the
  browser from its upload
  (`web/src/lib/skills/bundleUpload.ts:readUploadedFileText`), up to 1 MB as the server shows it.
  A ZIP of supporting files lists the files it holds, so each one can show.
  A markdown file has the same rendered or source toggle as SKILL.md. In the
  rendered view, a link to a file of the skill opens that file
  (`sections/customize/SkillFileView.tsx:skillFileLinks`), a link with a scheme renders as
  `CompactMarkdown` renders it (`MarkdownLink`), and any other link is text.
  A built-in's files come from `skills/built_in.py:builtin_skill_files`, the
  one map of a built-in's files that the chat VM copy also uses. `SkillEditorPage` only
  creates a skill (`/app/customize/skills/new`, a subpage), in the same files-and-SKILL.md
  card (`web/src/sections/customize/SkillBundleEditor.tsx`). Create merges every
  added upload, without the removed files, into one ZIP
  (`lib/skills/bundleUpload.ts:mergeSkillFilesUploads`) and sends it with the
  sharing in one `POST /plugins/editor`, so the first version holds
  every file. A SKILL.md bundle replaces the text and
  the files after a confirmation.
  The skill comes from `GET /plugins`; only owners and editors read
  `/plugins/{id}/edit` (it is 404 for a viewer). A viewer of a custom skill
  reads the instructions and files by version ID
  (`/plugins/{id}/versions/{version_id}`: the `?version=` one, else the one
  they run), so the body, the picker and Download are one version; a
  built-in, or a viewer whose versions fail to load (with Retry), reads
  `/plugins/{id}/preview`. `ShareSkillModal` holds only the
  share settings. Admin Panel → Skills (`views/SkillsPage.tsx`,
  `sections/skills/AdminSkillsTable.tsx`; a plugin is on Admin Panel →
  Plugins, and each of its skills is a row here, "from <plugin>", with the
  plugin's access, no selection (the checkbox tooltip names the plugin) and only View details, which opens
  `/admin/plugins/{id}?skill=<path>`) has the Customize header (`sections/customize/CustomizeLayout.tsx`;
  Create), then an inventory table
  (`sections/customize/AdminTable.tsx`: an Opal `SearchableTable` of list rows, ten to a
  page, with the search and the marketplace, group and audience filters side by side, then the
  selected count and the bulk "…" (Installation for an organization-wide plugin manager, Edit sharing, Delete with the trash) at the end of the bar above
  the rows, where they show with no shift of the search or the filters; `AdminSkillsTable` owns
  the filters (the page keeps their selections, so they stay while an item's
  page shows), the search through `lib/customize/catalog.ts:searchItems` and the bulk
  actions for Admin Skills and Admin Plugins alike. Admin Skills also lists
  the built-in skills, as rows that only open. The marketplace filter keys on
  `skillOrigin` and the marketplace id, in two titled groups: the
  organization's library, uploads and GitHub marketplaces by shown title,
  then Onyx's built-ins. With both groups, a group of several marketplaces
  starts with a row that keeps all of them. The group filter offers the
  groups of the chosen marketplace; the audience filter keys on
  `sections/skills/useSkillAudience.ts:audienceKind`; Name through `AdminNameCell`, with one
  badge (Has errors from `useSkillStatusBadge`, Pending review or
  Unpublished changes; no Required badge, since Audience says Required),
  Marketplace, Version, Capabilities on Admin Plugins (counts of skills,
  needs and hooks), a hidden Updated column, Audience (the install setting
  or who has access; on a phone the column hides and the audience takes
  the name's description line), row menu (`lib/skills/hooks.tsx:useAdminRowMenu`:
  Upload new version and Version history on Admin Plugins, Installation
  for a global `MANAGE_PLUGINS` holder through
  `PATCH /api/plugins/{id}/share`, Copy link) with Share and
  Delete: the trash, whose confirmation names the skill; the bulk Delete
  confirmation lists each selected skill) above which a publish request banner stays (its
  Review opens the requests in a dialog, and a request's Review swaps it for
  the review dialog: the version's files in a `SplitCard`, each opening its
  text or its diff from `/plugins/{id}/versions/{version_id}/file`, with the
  changed paths from `.../changes`); a row opens
  the same skill page at `/admin/skills/[id]` in place of the inventory
  (`web/src/app/admin/skills/layout.tsx` keeps the page mounted), and Create opens
  the create pages at `/admin/skills/new` (`sections/customize/SkillCreatePages.tsx`,
  shared with the Customize tab). The skill, integration and plugin pages share
  `sections/customize/CustomizeDetailLayout.tsx` (header, underline tabs, the
  breadcrumb subpage through `CustomizePanel`, with a back link in place of
  the breadcrumb on a plugin page, and `DetailOverview`:
  `DetailColumns` with the description, or the cards the user edits in place
  (`main`), in a `DetailSection` card beside the facts card, also a
  `DetailSection` with each label above its value and an optional pencil;
  `sections/customize/DetailSection.tsx` holds the card, its rows and the
  columns, which the integration create and Configuration sections also use). `CustomizePanel` shows one loader until the item is known
  from the cached list, so the title trail never changes after it shows; an
  item that is not in the list shows the list's crumb, or the back link of a
  plugin page, and a "not available" message (`notFound`). **Detail header.** `CustomizePanel` takes typed
  `header` slots (`DetailHeader`), never free actions, and owns their order:
  gear Edit (`edit`, tertiary icon, the tooltip names the object, or "Manage
  in Admin" when it links to the admin page), trash Delete (`remove`, a delete
  for everyone after a confirmation that names the object), one labeled
  `secondary` (Share, Test connection, Run once, Sync now), the
  `primary` slot (`sections/customize/HeaderPrimaryButton.tsx`): a toggle on
  a detail page (Enable, Connect or Connect my account as the primary
  button; Disable, Disconnect or Disconnect my account as a plain
  secondary) or a plain primary action on a list page (Add on the
  marketplace list).
  In flight, the button keeps the label and look of the action that was
  clicked (an optimistic toggle or the refresh after Connect does not flip it), shows its loader and
  ignores clicks, with no disabled state. Then Try in chat when it is a
  button (below), then the "…" `overflow` menu, only when it has items. The
  labeled `secondary` button can take an icon (`secondary.icon`); the other labeled buttons have none, and the gear, the trash
  and the "…" are icon buttons. An empty slot takes no space.
  A lasting block (Required, Always on)
  has no primary action: the `badge` sits beside the title (`SettingsLayouts.Header`
  `badge`). Disable only turns a skill or plugin off
  (`sections/customize/skillToggle.ts`); Delete is always the trash. The
  marketplace detail page deletes the marketplace and its plugins for
  everyone from the trash, and puts Default Access and Replace login in
  `overflow`, and the automation page puts Pause or Resume there.
  `tryInChat` places itself: a labeled button when it is the header's only
  button, else the last item of "…" (the skill page and a plugin's skill
  page, once on; `lib/chat/mentions.ts:skillChatHref` with the `/` menu's
  name). With `shown`, it is the header's one filled button, right after
  the primary action and before "…", and that toggle is a plain secondary
  (the agent page's Chat, with its own `label`). Rows never have Try in chat.
- **Access at import.** Multiple-ZIP upload accepts one set
  of sharing settings for the selection. The single-skill editor accepts
  sharing before creation. These use the same sharing checks as later edits.
- **In chat**, the agent sees the names and descriptions of the user's
  enabled custom skills and, when the turn has the sandbox tools, the
  available chat built-ins (`skills/built_in.py:CHAT_BUILT_IN_SKILL_IDS`:
  pptx, and artifact while Artifacts is on). A built-in whose provider sets `requires_tool` comes only to an
  agent with that tool (`skills/built_in.py:skills_for_tools`, used by the
  catalog and both skill tools), and is in no picker: `plugin-management`
  requires `search_plugins`, the OpenAI connector directory function, and
  says when to offer apps ([[mcp-and-custom-tools]]).
  A chat built-in whose provider sets `needs_sandbox=False` is in every
  signed-in user's chat, with or without the sandbox tools: deep-research
  (`onyx:deep-research:run`, a built-in in the plugin layout
  `backend/onyx/skills/builtin/deep-research/skills/run/`), instructions alone, available while the
  `deep_research_enabled` setting is not off. So every signed-in chat has a
  catalog and the skill read tools, and the model can load deep-research
  itself when its description matches. The `/` menu hides it in multi-model
  and incognito chats (`sections/input/AppInputBar.tsx`); the server still
  lists it there. A chat built-in can also ship agent definitions as
  `agents/<name>.md` beside its skills (`skills/built_in.py:_plugin_agents`,
  the Claude Code subagent format: Onyx honors `name`, `description`,
  `tools`, `disallowedTools` and `maxTurns`, and ignores the other fields,
  also `hooks`). A chat gets the definitions of the built-ins whose skills it
  lists, as `onyx:<built-in>:<agent>`, and its agents can start them
  ([[agent-runtime]]). The registry refuses a definition that names a tool
  outside `tools/constants.py:AGENT_DEFINITION_TOOL_NAMES`. Deep research
  ships `onyx:deep-research:researcher`
  (`backend/onyx/skills/builtin/deep-research/agents/researcher.md`): search
  and read tools only, 9 steps, and its SKILL.md starts every research agent
  with that type. An uploaded
  plugin's `agents` stay an unused part. The request option
  `deep_research` is a second way to send the pick: `prepare_chat_turn` adds
  the pick to the request's `mentions` once
  (`skills/chat.py:with_deep_research_pick`) and clears the option, so the turn
  is a chat turn with the skill. The option, not a typed
  pick, is refused in an incognito chat and in a project (`BAD_REQUEST`,
  before the question is saved) and in a multi-model send (a
  `VALIDATION_ERROR` stream error,
  `chat/process_message.py:handle_multi_model_stream`). No model size rule
  applies. A regeneration with the option adds the pick to its response, as a
  regeneration with the pick does. An anonymous user's request is refused,
  because the user's chat lists no built-in. A question whose skill pick
  is left out is
  refused (`skills/chat.py:require_skill_picks`: for deep research
  `FEATURE_DISABLED` when the setting is off, else `BAD_REQUEST`): a direct
  send before it is saved, a queued or interrupting message as a failed
  response that shows the refusal's text. Left-out integration picks are
  dropped with no error. A message sent into a running
  response has its picks accepted against that response's skills
  (`chat/run_store.py:receive_inputs`), and a pick it cannot use is dropped
  with no error. In this catalog, a skill's
  `metadata.short-description` replaces its description when it has one;
  `skills_list` shows the full description. The agent reads a skill's
  SKILL.md with its skill read tool (`skills_read`, or `skill` for Claude
  models) when the task matches.
  A skill the user mentions in a message adds its SKILL.md, frontmatter
  included, right after the message, as it was read when the message was
  accepted, at the version the user ran. A SKILL.md over 8,000 bytes is cut
  there, with a note that gives the character to continue reading from; it
  names no tool, so a model of either tool family reads it. History keeps that text, so a later edit, a deletion or lost access
  does not change what earlier turns see. A skill that cannot be read when
  the message is accepted is not applied. In a turn with the sandbox tools,
  the SKILL.md (from `skills_read` or a pick) of a skill with other files
  starts with a `Skill files: /var/lib/onyx/skills/<folder>/ (read-only)` line that tells
  the model to call `load_skill` first (`skills/content.py:read_chat_skills_md`;
  a custom version with no `file_manifest` keeps the line).
  `load_skill` copies the skill's files, built-in or custom, at the version
  the user runs then, into that folder; reads and picks copy nothing. The
  folder is shared by the user's chats on the VM, one copy per skill; a new
  version replaces it. To change a file, the agent copies the skill into its
  working directory. Without the sandbox tools, chat cannot open a custom
  skill's other files. Chat has its own tools for search, browsing and
  images.
  A built-in is a built-in plugin in code (`BuiltInSkillDefinition.skills`):
  one skill with SKILL.md at its root, or one skill per
  `skills/<name>/SKILL.md`, as in an uploaded plugin version. Each skill of a
  built-in plugin is one chat skill, and a chat loads each skill into its own
  folder. Built-ins have no rows; their `ChatSkill.version_id` is the
  built-in's id (`BuiltInSkillDefinition.id`), with `built_in_skill_id` set.
  In the chat input, `/` at the start of a word opens a picker of these
  skills, with a **Manage skills** row that opens Customize → Skills (`lib/skills/hooks.tsx:useChatSkills`, from `GET /api/plugins/chat-skills`),
  filtered without case by a prefix of the name read from the start of any `:`
  segment, so `/deep` finds `onyx:deep-research:run`. A row with a source prefix also shows the source. In an incognito or multi-model
  chat the picker leaves built-ins out (`useChatSkills({ builtIns: false })`).
  The web starts deep research only by this pick. It has no Deep Research
  button and sends no `deep_research` flag.
  A row shows the skill's short
  description when it has one, else its description. A skill change in the
  library, the skill editor, a plugin's page or an app connection
  fetches the list again (`lib/skills/cache.ts:refreshSkillLists`). Other
  changes, such as one from another tab or user, show after the chat input,
  or a scheduled task prompt gains focus, unless a fetch of the list started in the last minute; a
  window focus does not fetch the list. A message mentions at most 20 skills: at that
  limit, the picker offers only the skills already picked, and each request
  sends only the first 20 (`lib/chat/mentions.ts:requestMentions`). The query
  runs from the `/` (or `@`) through the caret to the next whitespace; before
  the caret it can hold spaces, so `/google cal` and `@Data An` match names of
  several words, and the picker stays open across a space only while
  something matches. A trigger followed by a space, or a new line in the
  query, opens nothing.
  Typing or deleting opens the picker or changes its query. Skills or
  integrations that load after the user typed a `/` word match that word too,
  while the input keeps the focus and the caret and the picker was not
  dismissed. A paste, a drop and any other caret move, such as a click or an arrow key, close it,
  and a word that matches no skill closes it. Esc hides it until the user deletes the
  `/`. A pick replaces the whole word with a mention tile that reads `/name`
  (`lib/skills/hooks.tsx:useEntryPicker`).
  Every prompt input has this menu: one editable element
  (`web/src/sections/input/RichPromptEditable.tsx`) with one menu hook
  (`lib/chat/hooks.ts:useMentionMenu`) serves the chat input, `BaseInputBar`
  (no menu) and the form field `web/src/sections/input/PromptInput.tsx` (Formik:
  `web/src/sections/input/PromptInputField.tsx`). The field's menu offers the integrations whose ids
  the form passes. A field that fills in placeholders also has a `{{` menu
  (`lib/chat/hooks.ts:usePlaceholderMenu`), in its own `EntryPickerPopover`;
  [[chat-frontend]] owns it. Do not put the field in an `InputVertical` with
  `withLabel={true}`: the implicit label sends a click in the text to the
  first button of the row. The automation prompt saves its picks
  (`scheduled_task.mentions`), and each run sends them as the message's
  mentions (`scheduled_tasks/executor.py`); a prompt edit drops a pick whose
  `/name` the prompt no longer holds as a whole word, longer names first
  (`operations._mentions_in_prompt`, the rule of `lib/chat/mentions.ts:wordMentions`,
  which also shows a saved pick as a tile on each such `/name`).
  Agent instructions and reminders, project instructions, the admin system
  prompt and Team Context keep only text: the tiles come back from each
  `/name` of a known entry that is a whole word
  (`lib/chat/mentions.ts:textMentions`), and the model reads the name as a
  hint and reads the skill itself
  (`backend/onyx/tools/tool_implementations/skills/skill_tools.py`).
  Each `GET /api/plugins/chat-skills` entry has `for_everyone`: a built-in,
  or a published plugin that is Required or Installed by default with no
  group setting that lowers it (`db/plugin_access.py:skills_on_for_everyone`; both the published and the current version must hold the skill).
  `PromptInput` marks a skill tile (`lib/richInputTile.ts:setSkillTileWarning`)
  when the user lacks the skill, and, with `shared` (shared agents, the
  admin system prompt, Team Context), when `for_everyone` is false. A run
  whose pick the owner lacks fails with the reason from
  `skills/chat.py:require_skill_picks`. The tiles are the mentions: only a pick
  mentions a skill, so typed or pasted `/name` text does not. Removing a tile
  by delete or cut removes its mention, and undo brings it back. A draft,
  a failed send's restore and voice input keep each tile where it was, also
  against other text such as `(` or a word typed after it, and leave typed
  `/name` text as text. Voice auto-send sends only the mentions whose
  `/name` is still in the sent text. A message with picks that the user sends while a
  response runs carries its mentions like any pending input: a send applies
  them in the running response when the response accepts the message, and a
  queued or interrupting message applies them in its own turn. In the owner's chat
  view, a sent question shows each skill it mentioned as a chip, first from
  the picks and then from the recorded mentions. A message accepted during a
  response shows the mentions of its `user_message` packet, live and after
  reload. A shared view of the chat
  gets no mentions.

When it fails:
- A bundle with bad frontmatter, an unsafe path, the reserved name `onyx`
  for a skill or plugin, or a `.template` file is rejected with a message.
  A direct upload over a size limit, or one that takes the user past
  `skills/limits.py:SKILL_WRITE_MAX_FILES` files, is rejected with a 413 that names the limit. Batch uploads
  list the Skill in `not_imported`.
  A frontmatter field that Onyx does not read (`license`, `compatibility`,
  `metadata`, `allowed-tools`) with a value it cannot read is kept as written
  and does not block the skill. Messages name the field in plain words.
- When two skills still share a name after the source prefix, for example
  the same repository added as a personal and a company marketplace, the
  first keeps it (Architecture, Skill names) and each other one loads with
  `-` and 6 hex characters of SHA-256 of its plugin id and skill path
  (`skills/naming.py:name_custom_skills`). No skill is left out for its name.
- A required skill rejects a toggle.

---

## Scope

This component owns the built-in skill registry; the plugin tables ([[#plugin-tables]]); bundle parsing and validation; built-in skill definitions;
GitHub marketplaces and their sync; the files
that a chat VM loads for a skill; and the skills library UI.

Neighbours own the rest:
- [[craft-sandboxes]]: the chat VM and the daemon call that installs a skill.
- [[sandbox-egress-proxy]]: app connection, action policy, and credential
  injection at call time. The sandbox proxy enforces policy, not the skill
  text.
- [[file-store-and-user-files]]: stores custom bundles as blobs.
- [[context-assembly]]: where the chat skills catalog and mentioned skills
  go in the prompt. [[tools-framework]]: how the chat skill tools run.

---

## Architecture

```
chat turn: load_skill            tools/tool_implementations/sandbox/sandbox_tools.py
  -> load_chat_skill_files       skills/chat.py: the user's chat skill by name
       build_chat_skill_files    skills/skill_files.py
         list_runtime_skills_for_user    db/skill.py: the one runtime gate, in keep
                                         order; each custom skill comes with the plugin
                                         version the user runs and its recorded size
         _assemble_skills                one fit loop: whole plugins within 900 MB and
                                         10,000 files; built-ins from disk, custom from
                                         the FileStore bundle of that version; each
                                         skill in the folder of its name
                                         (skills/naming.py), also written to its
                                         SKILL.md frontmatter name; resolves
                                         ${CLAUDE_SKILL_DIR}
  -> HarnessSandbox.install_skill   one skill into /var/lib/onyx/skills/<folder>
```

**One data model.** A custom skill is a plugin (`db/plugin.py`,
[[#plugin-tables]]) whose version holds one skill at the bundle root; the
skill id is the plugin id. An uploaded plugin's version holds its skills in
`skills/<name>/` and in the folders that plugin.json names, one
`plugin_skill` row each, or no skill
([[#plugin-upload]]). `db/skill.py` passes the `Plugin` row for a custom
skill and the registry definition for a built-in (`StoredSkill`). A built-in
has no row: `skills/built_in.py:BuiltInSkillDefinition` gives its id (derived
from its skill id, the same on every tenant), name and description, and
`db/skill.py:_built_in_skills` lists the available ones. Every read and write
of a custom skill uses the plugin rows: access, names, validity, bundles and
content. Built-in skills have no plugin. Old `skill` rows, built-in and custom, and the
tables `skill__user`, `skill__user_group` and `user_skill_preference` stay in
the database for a rollback, with no model; `alembic/env.py` keeps
autogenerate from dropping them. No code reads or writes them, except that a
skill delete also deletes the old row with the same id. Every query on
`Skill` filters `built_in_skill_id IS NOT NULL`. Lock order: the user's
preference lock, then plugin rows in id order.

**The runtime gate.** `db/skill.py:list_runtime_skills_for_user` decides what
a sandbox gets. It combines visibility, enablement
and the skill names (`_user_skill_selection`), bundle validity
(`is_valid` of the version the user runs not false) and built-in availability
(`_built_in_skills`). Every user gets each available built-in. These inputs stay independent. A
required skill still needs a valid bundle. No input checks an app connection.

**Enablement.** `db/plugin_access.py:load_user_plugin_states` is the one rule
for API responses, toggles, the write limit, the runtime gate and the admin
list. One query gives, for many users and plugins, the install setting,
visibility, the version the user runs, its skill names, whether it can run
(enabled and a version that is not invalid), its recorded size, the keep key and the user's
choice under the setting: required is on, default is on until an opt-out,
available is on after an opt-in, a hidden plugin is off and its saved choice
stays. Built-ins are on.
`db/skill.py:_user_skill_selection` reads it for one user.

**Skill names.** `skills/naming.py` is the one owner of skill names. For the
skills a user can run it gives each one a `SkillAddress`: the name that the
catalog, the skill tools, `load_skill`, `/` mentions and `GET
/api/plugins/chat-skills` use, and the sandbox folder. A built-in is
`onyx:<name>`, a skill of a built-in plugin is `onyx:<built-in>:<skill>`, a
skill of a plugin version (`skills/<x>/SKILL.md`) is
`plugin:skill`, and a standalone skill (SKILL.md at the root) has its plugin
name. The source prefix applies only within one kind: when two runnable
plugins share a plugin name, or two standalone skills share a name, each gets
its source in front. A plugin and a standalone skill with the same name keep
their names, because a plugin skill name has the extra `:skill` segment. The
source is the marketplace name as one
segment, `uploads` for the user's own "My uploads", or the sharer's handle
(the email local part as one segment, `alice` for alice@acme.com) for an
upload that another user shares (`name_custom_skills`). The source label is
the marketplace name or the sharer's email. A source prefix that would be
`onyx` or `uploads` without meaning that source gets `-marketplace` or
`-user` (`skills/naming.py:name_segment`). A name that
still clashes goes to the first in one order (`name_custom_skills`: a published
plugin, of the Organization library or a company marketplace, before
others, then the older plugin, then the skill path); each other one gets `-`
and the first 6 hex characters of SHA-256 of `<plugin id>/<skill path>` on its
last segment (more characters if that name is taken too). Every runnable
skill loads, so the suffix depends only on the skill and usually stays the
same when other plugins come and go. It changes when the first in that order
leaves, because the next one then gets the plain name, and when another
skill's name, plain or suffixed, takes or frees the 6-character candidate.
When the holder leaves and only one plugin keeps that plugin name, the
remaining skill also loses its source prefix. Only the word `onyx` is reserved, for
plugin and standalone skill names; `skills/naming.py:name_error` is the one check of
that and of the name grammar for uploads, the editor, plugin.json and
marketplace entries. The chat VM folder is the name with `:` replaced by
`--` (`skills/naming.py:skill_folder`); a name segment never holds `--`, so
each name has its own folder. Built-in Markdown files name their folder as
`${CLAUDE_SKILL_DIR}`, never a fixed path, which the chat VM copy and the
skill read path (`skills/content.py:read_chat_skills_md`) resolve. Chat finds a skill by
name with `db/skill.py:find_chat_skill`. No runtime address is stored: names can change
when the user's plugins change, and a re-sent pick under an old name drops.

**Chat.** `db/skill.py:list_chat_skills` is the one definition of the skills
chat gets: the custom skills the sandbox loads for the user
(`_UserSkillSelection.loaded`, the same selection as
`list_runtime_skills_for_user`: install settings, the user's choice, the name
order and a version that is not invalid), with the name, description,
`metadata.short-description` and id of the version the user runs. With
`with_sandbox` (a turn with the sandbox tools), it also lists
`list_chat_built_in_skills`, the built-ins that `load_skill` copies into the
VM; they do not depend on the user. Without it, it lists only the chat
built-ins with `needs_sandbox=False` (deep-research), whose SKILL.md
`skills/content.py:read_chat_skills_md` reads from the repo bundle. Anonymous users get none. `chat/process_message.py:prepare_chat_turn` reads it for the
turn's picks and reservation, each agent reads it once when it is built (for
its catalog), each skill tool call reads it, and so does each accepted
mid-run message with picks. The `/` picker reads it through
`server/features/skill/api.py:list_chat_skills_for_current_user`, which
returns `description` and `short_description`. `skills/models.py:ChatSkill`
makes each description one line (runs of whitespace become one space), and a
blank short description counts as none. Only the catalog and the picker
prefer the short description; `skills_list` shows the full one.
`skills/chat.py:render_skills_catalog` renders the catalog with Codex's
limits: 2% of the context window in tokens, where each line, newline
included, costs one token per 4 UTF-8 bytes, rounded up; 1,024 characters for
one description. If every line fits, descriptions are whole; else description
characters go to each skill in turn. Only the 1,024-character cut adds `...`;
a cut to fit the budget adds no ellipsis. If even the names do not fit, the
catalog keeps each name that still fits, in order, and ends with a line that
counts the omitted skills; if not even that line fits, there is no catalog. `tools/tool_implementations/skills/skill_tools.py:skills_catalog`
is the one builder of the catalog (`SkillsCatalog`: its text, its skills
and the integrations that they need and the user cannot use now). A pick is structured input,
as in Codex's mentions: a mention (`chat/mention_models.py`) is a
discriminated union on `type` with three kinds: a skill (`SkillMention`,
`{type: "skill", name}`), an integration of the agent
(`IntegrationMention`, `{type: "integration", integration_id}`), and an
agent that runs as a subagent for the message (`AgentMention`, `{type:
"agent", persona_id, name}`, at most
`backend/onyx/chat/mention_models.py:MAX_AGENT_MENTIONS` per message;
[[core-chat-loop#mentioned-agents]]). The request
rejects a kind it does not know. The client sends the
mentions in `SendMessageRequest.mentions`, or in
`PendingChatMessageRequest.mentions`, which `ChatInput.mentions` keeps for
the pending message. The server never parses message text. A message's
picks are accepted once, by `skills/chat.py:accept_picks`, in picked order.
An integration pick is kept when the integration is one that chat tool
construction gives the user for the chat (`integrations/access.py:mentionable_integrations`
through `chat_integrations`, so a scheduled run's chat takes its task's links;
read only when a message picks one), and is recorded as `RecordedIntegrationMention` (id, name, kind
and, for an MCP integration, the names of its servers). It stores no message:
`chat/models.py:mention_messages` builds its `<integration>` message
(`prompts/skill_prompts.py:MENTIONED_INTEGRATION_PROMPT`, the integration's name
and its tool name prefixes from `model_tool_name`: `mcp__<server>__` for each
MCP server, else `mcp__<app>__`; an MCP integration also gets its exact code
mode namespace `mcp__<integration>`)
from the record each time history loads. Skill picks are accepted against a
skill list: it resolves each skill in that list and reads the SKILL.md of all
picks in one batched read with the user's current access
(`skills/content.py:read_versions_skill_md`). The read gives the whole
SKILL.md, frontmatter included, as Codex does. Each text over 8,000 bytes is
cut there, with a note that gives the character to continue reading from.
A skill that is not in the list or whose SKILL.md cannot be read is not
recorded. The result (`AcceptedPicks`) keeps two lists: the records
(`RecordedSkillMention`: type, name, version id and skill path) and, for each
record, the `<skill>` message it gives the model (`PickedSkillMessage`:
version id, path, content and the token count taken at acceptance). Two
picks from one plugin version are two records and two messages, keyed by
version id and path (`chat/models.py:mention_messages`).
`prepare_chat_turn` accepts a question's picks against the turn's list,
after the checks that can reject the question (the `deep_research` option's
incognito and project checks), and stores the records in `chat_message.mentions` and the
messages in the deferred column `chat_message.skill_messages`;
regeneration reuses them. A regeneration whose request holds the deep
research pick, for a question without it, accepts that one pick for its
response (`skills/chat.py:regenerated_research_pick`): the turn's mentions
and captured history hold it, the saved question does not, and a pick that
cannot run is refused as for a new question. An incognito chat refuses that
pick the same way and accepts none: it runs no research agents, and its
regeneration reads the question back from temporary history. Only `db/chat.py:load_message_branch`, the branch
load for model history, loads `skill_messages`. Chat loads for display,
shared views and exports do not. A row of a content-free session stores no
skill messages; temporary history holds them. A send into a running response
is accepted when the run accepts it
(`chat/run_store.py:ChatRunStore.receive_inputs`), against the user's
current chat skills and the integrations of the store's agent
(`persona_id`), and its picks apply in that response. The accepted input (`ChatResponseItem.inputs`,
`AcceptedChatInput`) stores its `mentions` and `skill_messages`. Loading a
chat for display reads this column, so it parses the skill text of sends with
picks and drops it; that is accepted because such sends are rare. EE query
history returns its own type (`AcceptedInputSnapshot`) with the records only. API
fields and packets carry only the records, so no client gets the text. The
turn's ID packet and the message detail carry the records
(`ChatTurnSetup.mentions`), and the `user_message` packet of an accepted
send carries its records. A shared view empties both.
`AgentMessage` passes them to `HumanMessageBubble`, the chip path of a sent
question.
The composer (`sections/input/AppInputBar.tsx`) holds the mentions as
mention tiles in its input (`hooks/useContentEditable.ts`), so undo, cut and
code that replaces the text change them with the text. A send reads the text
and the tiles as one `lib/chat/types.ts:ComposedMessage`: one mention per
tile, each with `index`, where its `/name` starts in the text
(`lib/contentEditable.ts:readContent`). The server gets each mention once,
without `index`, and at most 20 of them
(`lib/chat/mentions.ts:requestMentions`). The draft, a failed
send's restore and voice transcription keep the indexes, so
`useContentEditable`'s `setMessage` puts each tile back at its index. Only
server data has no index: a withdrawn queued message, an edited question and
the chips of a sent question place each recorded mention on the first
`/name` of its skill that no other tile holds, longer names first
(`lib/chat/mentions.ts:placeMentions`). Older drafts, plain text or mentions
without an index, restore by that rule too. Placement also takes `@name`,
because messages sent before the `/` trigger hold their mentions that way;
the composer writes only `/name`. A mention is identified by
`lib/chat/mentions.ts:mentionKey`: a skill by name, an integration or agent by
id; an integration's `/name` is its display name and can hold spaces. The `/` menu
(`lib/skills/picker.ts:PickerSections`) lists the skills, then the agent's
connected integrations (`useAgentChatIntegrations`), each matched when its
name, read from the start of any word, starts with the query (case and
repeated spaces ignored). Only the `{{` menu fills
`PickerSections.placeholders`. A click on a row of the input bar's Integrations menu
(`lib/integrations/hooks.tsx:useChatIntegrationsView`) appends the same mention. The picker opens at
a word start (`lib/skills/picker.ts:detectPickerTrigger`), but a tile can sit
against any text. An edit sends the recorded mentions that its text still
has, and a resend or regeneration sends the recorded mentions. The agent preview passes its skill mentions to
the new chat in the `skills` URL parameter. Each stored skill message
becomes a user-role `<skill>` message right after the message that picked
it: `chat/chat_utils.py:convert_chat_history` for a question and
`chat/models.py:accepted_input_messages` for an accepted send
([[context-assembly]]). Old turns are never read again, so a deleted or
revoked skill keeps its text in old turns, as in Codex. The read
(`db/plugin.py:get_visible_versions_skill_md`) returns text only for versions
of skills the user can see at acceptance: the pinned version decides the
content, and current access decides whether it is read.
`chat/execution.py:construct_chat_tools` adds `skills_list` and the skill read
tool, `skills_read` or `skill` for Claude models
(`tools/tool_implementations/skills/skill_tools.py`) when the user has a chat
skill when the turn starts (`ChatTurnSetup.chat_skills`), and in every
code mode chat of a signed-in user, so a first skill does not change the run tool's functions,
whatever the agent's tool selection; restored and child agents get them with the other
configured tools. The tools hold only the user: each
call reads the user's current chat skills (`list_chat_skills`), and
`skills_read` reads the SKILL.md, frontmatter included, of the version the
user runs now, with the same access check, in parts of up to 32,000
characters that a `start_char` offset continues. The catalog is a snapshot:
each agent loads the user's chat skills once, when it is built
(`tools/tool_implementations/skills/skill_tools.py:skills_catalog`), and renders it for its own
model's window, so the catalog stays the same across the agent's steps. The
chat context snapshot keeps the catalog of a warm chat's prompt prefix, and a
reminder tells of skills added or removed ([[context-assembly]]).

### Chat authoring

`chat/execution.py:construct_chat_tools` adds the skill authoring tools
(`tools/tool_implementations/skills/authoring_tools.py`) when
`ChatTurnSetup.skill_authoring` is set: the owner's own turn (`owned_turn`,
as for the sandbox tools: no incognito, bot, multi-model, deep research or
other user's chat), not the chat of a scheduled run, and a user with
`BASIC_ACCESS`, which the skill editor needs (chat needs only `WRITE_CHAT`).
`skill_files` lists
the skills the user may edit, a skill's files, or a file's text, in one
shape for every family; the file tools take the family's file tool shape
(`SKILL_AUTHORING_SHAPES`: `skill_apply_patch`, or `skill_edit` and
`skill_write`), as the sandbox file tools do. A `skill_apply_patch` hunk
must match one place after the hunk before it
(`update_contents(unique=True)`), as a `skill_edit` `old_string` must; the
sandbox `apply_patch` keeps Codex's first match. Paths are
`<folder>/<file>`, where the folder is the skill's name, or its id when two
editable skills share the name or the name looks like an id
(`find_editable_skill` tries the id first). Every tool goes through
`skills/authoring.py`: the editable skills are standalone custom skills that
`plugin_editable_by_user` allows and that no GitHub marketplace syncs
(`db/skill.py:_chat_editable_skill_filter`); a call's changes build each skill's bundle
(`skills/bundle.py:write_custom_bundle_files`), and `SkillDrafts.save`
creates a skill in the user's uploads, on for the user
(`create_custom_skill__no_commit`, `enable_new_skill__no_commit`), or adds
one version (`replace_skill_bundle` with the base version, so a concurrent
save is `PLUGIN_VERSION_STALE`), all in one transaction. A name folder and
an id folder of one skill share one draft. The save stores every bundle
first, then locks the changed skills in id order
(`db/skill.py:lock_skills_for_save`), so two editors who change the same
skills cannot deadlock; a failed save deletes every bundle that it stored.
One call holds at most `STAGED_BUNDLES_MAX_BYTES` of current bundles when it
changes several skills. The end packet
(`ApplyPatchEnd.skills`) names the saved skills. The tools have no approval:
the model can change any skill the user may edit, including one shared with
others; a published skill keeps its published version until the author
publishes.

---

## Contracts and traps

1. `shared-read-predicates` **Every new read path must use the shared
   predicates.** Reads use `db/skill.py:fetch_skill` and `list_skills`
   (`_visible_custom_skill_select`). Edits use `db/skill.py:fetch_editable_skill`
   (`db/plugin_access.py:plugin_editable_by_user`). A query on `Plugin` without them skips sharing. The
   reads list every plugin; `SkillResponse.kind` is `plugin` when the version
   the user runs is not a skill (`db/plugin_access.py:holds_one_root_skill`).
   An edit of the files (`server/features/skill/api.py:_editable_skill`)
   finds only a skill, after it refuses a synced plugin with 400; the access routes (share,
   publish, review, restore, delete, bulk) pass `any_plugin=True`. The version
   reads (list, preview, file, ZIP) use `fetch_skill`. Both read
   the plugin tables through `db/plugin_access.py`: visibility and the install
   setting come only from `db/plugin_access.py:_user_plugin_pairs` (through
   `visible_plugin_ids` and `load_user_plugin_states`); edits and Upload New Version use
   `plugin_editable_by_user`: the author, an EDITOR share, a group manager in
   scope, or an organization-wide MANAGE_PLUGINS holder. A `plugin__user_group`
   row with no permission holds only a group install setting and grants
   nothing. Only such a row can be `NOT_AVAILABLE`: a row with a share and
   `NOT_AVAILABLE` is refused (400, "Remove the group's share first"). The
   author and a direct share get at least available, also past a group
   `NOT_AVAILABLE`. Built-in skills have no plugin and keep their skill
   rows. A scoped manager edits a private skill only when every group share is
   in their groups and every user share goes to a member of those groups. One
   SQL predicate, `db/plugin_access.py:plugin_in_managed_scope`, decides it for
   the edit check and the response permission. Such a manager adds a user
   share only for a member of their groups, and cannot give themselves
   EDITOR (403, `db/plugin.py:_check_user_shares_in_managed_scope`). Editor
   rights that the manager could grant themselves (their own user share or a
   managed group's share) do not lift the rule.
2. `enablement-not-preference-row` **Never infer enablement from a preference
   row.** Use `db/plugin_access.py:load_user_plugin_states`. It reads
   `user_plugin_preference` and the install setting that applies to the user
   (the plugin's setting or
   its marketplace default, the most open non-default group setting, and at
   least available for the author or with a share). Disable writes `enabled=False`; it does
   not delete the row. A required policy overrides an opt-out without deleting
   it, so the opt-out returns when the policy goes back to default.
3. `name-uniqueness-in-db` **Only plugin.name is unique, per marketplace.**
   `uq_plugin_marketplace_name`: a user create, upload, publish or transfer
   with a name that the target marketplace holds is refused with `CONFLICT`
   and `taken_name` in the body
   (`db/plugin.py:plugin_name_taken_error`), also when a concurrent create
   takes the name first. The UI asks for another name
   (`web/src/sections/skills/TakenNameField.tsx`) and blocks a taken one. The
   inner skill names of a multi-skill plugin repeat across plugins; never
   compare one with `plugin.name`. Only a standalone skill (SKILL.md at the
   bundle root) is named `plugin.name`; a skill of a plugin is `plugin:skill`,
   also when the plugin has one skill. Skills with one name can all be on; `skills/naming.py`
   gives each its own name and folder (Architecture, Skill names), so a
   toggle never refuses for a name. Every write that
   enables a preference first takes `db/skill_limit.py:lock_user_skill_preferences`,
   a `FOR NO KEY UPDATE` lock on the user row. The lock serializes one
   user's writes against the skill limit. The
   lock does not block the `FOR KEY SHARE` locks that foreign-key checks take,
   so sharing writes that reference the user still run. A new preference
   writer, such as an auto-enable, must take the same lock.
   A name that still clashes after the source prefix goes to one skill,
   because the name gives the sandbox folder, so a duplicate never fails a
   load.
4. `name-immutable` **A skill name never changes.** The frontmatter `name`,
   `Skill.name` and the bundle's wrapper directory, when there is one, must
   match (`skills/metadata.py:parse_skill_document`). Storage removes the
   wrapper. A user cannot rename a skill. Onyx owns a custom skill's name:
   `plugin.name`. The SKILL.md name only pre-fills it, so a `-N` rename on
   publish or transfer changes the name in every response, the skill names,
   chat and the sandbox (`skills/naming.py`, `load_plugin_access`), and the
   stored frontmatter keeps the old name. Only the name `onyx` is refused,
   for a plugin or a standalone skill. A marketplace can be named `onyx`; its
   source prefix is then `onyx-marketplace` (`skills/naming.py:name_segment`).
5. `validate-before-sandbox` **Validate before content reaches a sandbox.**
   `db/skill.py:list_runtime_skills_for_user` runs
   `skills/validation.py:validate_stored_custom_skill` (it checks the skill's
   name and the SKILL.md) on each runnable standalone version that is still
   unclassified before it names the skills, so an invalid version takes no
   name or source prefix and a valid skill with its name loads in one pass.
   `db/skill.py:persist_skill_validity` writes the result to the plugin
   versions that hold that bundle and are still unclassified. Read-only
   requests (the catalog, `GET /api/plugins/chat-skills`) never validate,
   because a GET never writes; they see the result after the first
   `load_skill`. `_assemble_skills` unzips a standalone version only when its
   `is_valid` is true.
   Writes check four limits in `skills/bundle.py:normalize_custom_bundle`:
   the ZIP size, the ZIP file-list size ([[#bundle-file-list-memory]]), the
   size of each file and the expanded total. No limit counts files. Check
   both the incoming and normalized ZIP sizes. Raw uploads use the per-file
   read cap; ZIP uploads use the ZIP cap.
   Stored-bundle reads follow `bundle-size-limits`.
6. `templates-built-in-only` **A skill holds no templates.**
   `skills/bundle.py:normalize_custom_bundle` and
   `skills/bundle.py:update_custom_bundle_files` reject `.template` files.
   No code renders a skill; only `${CLAUDE_SKILL_DIR}` resolves
   ([[#skill-dir-placeholder]]).
9. `sharing-single-entry` **Every share, publish and install setting change
    goes through `db/plugin.py:apply_plugin_access_change__no_commit`.** It
    takes a set of plugin ids, a `PluginAccessChange` (user and group grants,
    group settings with no share change (`PluginGroupSetting`: creates a
    setting-only row; None removes the setting and deletes a row with no
    permission), `publish`, a three-state company install setting, and a mode:
    replace or add-only) and the actor. A skill has no access of its own: the skills API
    passes the plugin with the skill's id. The function locks the plugins in
    id order; checks the rules once for the set;
    writes each plugin in a savepoint, so one failure rolls
    back that plugin only. The routes then commit once. The skills layer
    calls it through `db/skill.py:share_skill__no_commit` (share route, editor
    create, patch visibility, imports with access settings) and
    `db/skill.py:bulk_share_skills__no_commit` (bulk, add-only shares, no
    group settings).
    `db/skill.py:replace_skill_shares`, `set_skill_installation_policy`,
    `set_skill_public_permission` and `transfer_skill_ownership` are thin
    callers with no actor, so they skip the permission checks. Do not write
    `plugin__user` or `plugin__user_group` anywhere else.
    Rules: a company install setting needs organization-wide `MANAGE_PLUGINS`
    (`has_global_permission`; never `has_permission`, which accepts a scoped
    grant). In `SkillShareRequest`, a missing `installation_policy` changes
    nothing, null means the marketplace default, and a value (AVAILABLE too)
    is the skill's own setting. A group
    keeps its install setting when the change does not set one, also when its
    share is removed (the row stays with no permission). Group settings come
    only from `group_settings` and need global `MANAGE_PLUGINS` (else 403); a
    group manager cannot set one. A group row with a share cannot be
    `NOT_AVAILABLE`. With `Settings.plugin_sharing`
    off, only global `MANAGE_PLUGINS` adds a share or changes its level
    (`db/plugin.py:check_sharing_allowed`); removing one stays allowed. A
    transfer keeps the old owner as an editor, so it is refused too
    (`server/features/skill/api.py:transfer_current_user_skill_ownership`).
    A change takes effect when a chat next loads the skill; nothing is pushed.
    A marketplace default (the
    Organization library or a company GitHub marketplace) is written by
    `db/plugin.py:set_marketplace_default__no_commit`, which refuses
    `REQUIRED` only for the Organization library (a company marketplace can be
    Required, as in Claude). EDIT on a skill is not enough
    to change its groups: any
    change to the group set or levels is a `MANAGE_PLUGINS` action within scope
    (`auth/scoped_permissions.py:assert_within_scope`, [[authorization]]).
    Without it, an owner could push a skill into any group manager's scope.
    The check includes every current group share, so the share dialog
    (`web/src/sections/modals/skills/ShareSkillModal.tsx`) makes all group shares read-only for a scoped
    manager while one is outside their scope.
    It compares against the stored plugin group shares (rows with a
    permission), and the privacy check uses the stored visibility and the
    request, so a public-to-private change in the same request cannot get past
    it. Publishing needs the author or global `MANAGE_PLUGINS`
    (`db/skill.py:ensure_can_edit_org_visibility`; the patch route calls it
    too). `db/skill.py:_publish_requested` checks every request for
    organization access: it refuses organization `EDITOR` and a change from
    published to private, for every route, bulk included. The admin
    Publishing setting then decides what a publish does
    ([[#publishing-review]]). A publish moves the
    plugin to the Organization library (`db/plugin.py:publish_plugin__no_commit`);
    a name clash there returns `CONFLICT`. Only global `MANAGE_PLUGINS` deletes
    a published or a required skill
    (`db/skill.py:delete_skill_for_user__no_commit`); the card, bulk menu and
    editor hide Delete to match. A transfer moves a private plugin to the new
    owner's "My uploads", and a name clash there returns `CONFLICT`. A
    private custom skill must have an owner: `ck_private_skill_has_owner`
    rejects a private skill with no author, so transfer or delete private
    skills before their owner is removed.
    Agents apply a looser form of the rule
    ([[agents-personas#group-share-needs-manage-agents]]).
    `POST /plugins/bulk` sharing applies one change to every skill the user
    can edit, reports refusals and failures per skill, and commits once. A refusal for the whole set, such as
    a scope or install setting refusal, fails every skill. Bulk delete applies
    each item in a savepoint. Bulk enable and disable change only the caller's preference.
    `POST /plugins/skill-bundles` and GitHub import create each bundle through
    `db/skill.py:create_skill_from_bundle__no_commit`, one savepoint per skill,
    so a bad bundle or a taken plugin name lands in `not_imported` and the
    other skills still import.
10. `built-ins-have-no-rows` **A built-in exists while its
    `skills/built_in.py:_REGISTRY` entry does.** Adding or removing one needs
    no migration. Its id never changes (`_BUILT_IN_ID_NAMESPACE`): saved
    chats hold it. The `skill` rows that
    releases before this one seeded stay for a rollback and are not read, so
    the id of such a row finds no skill.
11. `skill-dir-placeholder` **Skill paths resolve to the sandbox folder.**
    `skills/skill_files.py:_prepare_skill_files` sets the frontmatter `name`
    of a skill's root SKILL.md to its name and replaces each
    `${CLAUDE_SKILL_DIR}` in every UTF-8 Markdown file of the skill with
    `<root>/<folder>`: `/var/lib/onyx/skills` (`CHAT_SKILLS_PATH`) for a chat
    VM copy. In a turn
    with the sandbox tools, `skills/content.py:read_chat_skills_md` resolves
    it to the same chat folder in the text the model reads. Only the
    sent bytes change. The stored bundle, its SHA-256 and non-Markdown files
    keep the placeholder. A changed Markdown file over the per-file limit skips that whole
    Skill with a warning. The resolved bytes count in the run-time total
    ([[#runtime-skill-limit]]). Files without placeholders keep their previous
    delivery behavior.
12. `bundle-size-limits` **Upload limits do not apply to saved bundles.**
    `skills/bundle.py` limits are constants, not env vars: 25 MiB per file and
    100 MiB expanded for every bundle, plus a 25 MiB ZIP for new
    uploads. Stored reads
    (`skills/validation.py:read_stored_bundle_bytes`) stop at
    `STORED_ZIP_MAX_BYTES` (the expanded-total limit), and an edit that would
    save a larger ZIP is refused, so every saved bundle loads again. They skip
    the ZIP-size limit. `skills/validation.py:validate_stored_custom_skill`
    returns `is_valid=None` for `PAYLOAD_TOO_LARGE`, so a chat load skips the Skill
    without saving it invalid. Edits that cannot add files (a SKILL.md rewrite, a
    file removal) and the editor's re-ingest use
    `skills/bundle.py:normalize_stored_bundle`, so a saved bundle over the ZIP-size
    limit stays editable. Merges that add files keep the upload
    limits, so repeated merges cannot pass them. A full-replacement upload in the
    editor does not read the current bundle. One limit applies to every new
    version, edits included: `skills/bundle.py:check_skill_md_size` refuses a
    SKILL.md over `SKILL_MD_MAX_BYTES` (256 KiB) or with a NUL character
    (400), because each version stores the text in a Postgres text column.
    `skills/ingest.py:ingest_skill_bundle` and the GitHub preview call
    it. Only direct uploads return 413. Batch uploads report
    `not_imported` and GitHub previews mark the Skill unavailable.
13. `bundle-file-list-memory` **ZIP metadata memory has a fixed bound.**
    Every Skill ZIP opens through `skills/bundle.py:open_bundle_zip`, which uses
    `file_processing/zip_limits.py:open_zip_within_directory_limit`. `zipfile`
    keeps one `ZipInfo` (about 550 bytes) for each file-list record, so a small
    ZIP with many empty entries can use hundreds of MiB. The opener limits the
    bytes `zipfile` reads while it opens: 1 MiB of file list for uploads
    (`ZIP_DIRECTORY_MAX_BYTES`) and 4 MiB for saved bundles
    (`STORED_ZIP_DIRECTORY_MAX_BYTES`). Over the limit is a 413
    `zip_metadata_bytes`. `normalize_custom_bundle` finds duplicate and
    file-versus-folder paths by sorting the paths, not by building every parent
    path. The chat load checks a Skill's recorded size, or its zip directory, against
    the transport cap (`skills/limits.py:SKILL_RUNTIME_MAX_BYTES`, 900 MiB)
    before it reads the files ([[#runtime-skill-limit]]).
14. `plugin-tables` **A custom skill lives only in the plugin tables.**
    Migration `cdec9dd9ca3d` adds `plugin_marketplace`,
    `plugin`, `plugin_version`, `plugin_skill`, `plugin__user`,
    `plugin__user_group` and `user_plugin_preference` (`db/models.py:Plugin`
    and its neighbours), and fills them from each custom skill. Built-in
    skills get no plugin. A backfilled plugin has the id of its old skill
    row; a skill made later has no skill row. A plugin exists only for
    skills: an integration stands alone and has no plugin
    ([[mcp-and-custom-tools#access-grants-default-chat-only]]). A publish or
    a transfer to a marketplace that has the plugin name is refused, or
    takes a free name on request (`db/plugin.py:_move_plugin__no_commit`).
    A transfer can set a new `name` (`TransferSkillOwnershipRequest.name`);
    the API refuses the reserved name `onyx` there and in an upload `name`
    (`server/features/skill/api.py:_requested_name`, `skills/naming.py:name_error`).
    No foreign key checks the
    version pointers (`current_version_id`, `published_version_id`); write
    them only through `db/plugin.py`, which sets
    them to a version of the same plugin.
    Public and author-less skills go to the Organization library, published.
    Other skills go to the author's "My uploads". Only the admin user-delete
    transfer gives a duplicate name the first free `-N` suffix on
    `plugin.name` (`db/plugin.py:free_plugin_name` in app code). The stored SKILL.md name lives
    in `plugin_skill.frontmatter` (NOT NULL, a check requires a string
    `name`); the backfill seeds it with the name and description of the
    old skill row. No column stores the kind (skill or plugin):
    `db/plugin.py:is_skill_version` reads it from the layout of each
    version. Every write and read of a custom skill uses the plugin rows
    ([[#bundle-change-adds-version]]); the skill responses read
    `db/plugin_access.py:load_plugin_access`. The list and
    runtime names and descriptions come from the frontmatter of the version
    the user runs; a skill version takes `plugin.name` as its name. Migration `2d7510746863` adds `plugin_version.manifest`
    and `plugin_version.needs` (nullable JSONB, NULL for a skill version).
    An old custom skill row with no plugin is ignored. Migration
    `65f8d8cd1bf3` drops `ck_private_skill_has_owner`: old rows go stale, and
    the check would refuse a user delete. A user delete is refused
    while the user's "My uploads" holds a plugin
    (`db/plugin.py:private_plugins_blocking_user_delete`,
    `db/users.py:delete_user_from_db__no_commit`); the `CONFLICT` body lists
    them in `private_plugins`. Published plugins stay with no author. An
    integration of the user does not stop the delete: it loses its owner
    (`integration.owner_user_id`, ON DELETE SET NULL) and keeps its install
    setting and shares, so a private one stays private.
    `POST /manage/admin/transfer-private-plugins` (full admin) moves each
    of those plugins to one new owner in one transaction through
    `transfer_skill_ownership` with `on_name_clash="rename"`
    (`db/skill.py:transfer_private_plugins__no_commit`): a clash takes the
    next free plugin name, the response lists each rename, and shares stay.
    The admin user-delete dialog
    (`web/src/views/admin/UsersPage/UserActionModals.tsx:DeleteUserModal`)
    shows that list with a user picker, calls the transfer, then the delete. Migration `55bf66dd54dd` re-syncs every plugin from the
    skill rows once, before these reads, to fix rows that older code left
    stale; it copies `backfill_plugins_from_skills` instead of importing it.
    Reads of bundles,
    validity and content also come from the version: the runtime list, the
    chat load and the hash take the version each user runs
    (`db/plugin_access.py:version_user_runs`). The editor and the edits read
    the current version. The preview and `is_valid` in responses read the
    version the user runs.
    Content of a version comes from one function,
    `skills/content.py:read_version_contents`: `plugin_version.file_manifest`
    and `plugin_skill.skill_md` from the database, and the bundle only when
    they are NULL (a version copied from an old skill row).
15. `bundle-change-adds-version` **A file change adds a plugin version and
    keeps the old bundle.** Each create and each change to a custom skill's
    files goes through `db/skill.py:create_custom_skill__no_commit` or
    `db/skill.py:replace_skill_bundle`, which call `db/plugin.py`. In one
    transaction they take the user lock, then the plugin row, add the next
    `plugin_version` with its file list (`skills/bundle.py:compute_bundle_manifest`)
    and `plugin_skill` row, and move `current_version_id`. A save never moves
    `published_version_id`: on a published skill the organization keeps the
    published version until a publish update ([[#publishing-review]]). An editor save
    whose file list equals the current version's adds no version, and the
    route deletes the new blob. A version copied from an old skill row has no
    file list, so editor routes pass `previous_manifest`, the list of the
    stored bundle; the bytes of a rewritten ZIP differ even when its files
    do not. A bundle upload always adds one. An edit
    request may carry `base_version_id`; if it is not the current version,
    the edit gets 409 `PLUGIN_VERSION_STALE`. Skill responses return the plugin's
    `current_version_id`, read with the name and description; the editor
    returns the id of the version whose content it read, so the editor's base
    always matches its fields. An editor write (the PATCH, a file upload or
    removal) returns the version it made, or its base when nothing changed,
    not a later read: a save by someone else in between would otherwise
    become the base of the next chained write and skip its stale check. Routes no longer delete the
    previous bundle, because older versions still point at it
    ([[#bundle-retention]]). Each new version stores `plugin_skill.skill_md`
    ([[#bundle-size-limits]]). `skills/metadata.py:frontmatter_for_jsonb`
    drops a frontmatter value that JSONB cannot hold and keeps every other
    key; name and description are always the validated strings.
16. `bundle-retention` **Every version keeps its bundle while the skill exists.**
    Routes never delete a bundle on save, because the version still points at
    it. A skill delete, single or bulk, returns every version bundle and the
    route deletes them after the commit
    (`file_store/staging.py:delete_files_best_effort`).
17. `version-history-api` **Viewers read their version and earlier
    approved ones; changes use the EDIT policy.** The owner, editors and
    global `MANAGE_PLUGINS` list, preview, read and download every version
    (`GET /plugins/{id}/versions`, `GET .../versions/{version_id}`,
    `.../file`, `.../bundle`). Anyone else who can view the skill reads the
    version they run, whatever its review state, and each earlier version
    whose own newest `plugin_review_request` row is not `PENDING` or
    `DENIED` (a `PUBLISHED` row counts as approved)
    (`db/plugin.py:list_versions_user_reads`, `get_version_user_reads`,
    `viewer_reads_version`, `version_held_back`). Restore
    (`POST .../versions/{version_id}/restore`), `/changes` and `/activity`
    stay with editors. Any other version, or a version of another skill,
    gets 404. `review_status` is `published`, `pending`,
    `denied` or `draft`, from the published pointer and the plugin's newest
    review request (`db/plugin_access.py:review_state`). Restore needs
    `base_version_id` (409 `PLUGIN_VERSION_STALE`) and saves through the
    editor save path, so equal files add no version. The list gives the
    plugin.json version (`manifest_version`) of a plugin version. UI: the
    skill page's Contents tab and the plugin page's
    `web/src/sections/modals/skills/SkillVersionsTab.tsx`, both through
    `web/src/sections/skills/useSkillVersionActions.tsx`; a plugin version
    preview shows its skills and needs. The plugin page's Versions tab is a
    table with the version and its badges, the plugin.json version, the
    author and the save time. A version row's menu on the plugin
    page opens `sections/modals/skills/VersionFilesModal.tsx` (its files, or
    its changes from the current version) and downloads its ZIP. The files
    by folder (Opal `FileTree`, whose `describe` marks each changed file)
    and the file view (the card and viewer of the Contents tab,
    `sections/customize/SkillBundleEditor.tsx:FilesCard` and
    `sections/customize/SkillFileView.tsx:FileText`: a markdown file
    rendered with no front matter, or as source first in a review or a
    comparison, a one-line JSON file indented, else highlighted source, or
    the diff of a changed file) come from
    `sections/skills/VersionFiles.tsx:useVersionFiles`, which the review
    dialog and the plugin page's Files tab also use;
    `GET /plugins/{id}/versions/{version_id}/changes` compares with
    `base_version_id`, or with the published version when that is left out.
18. `publishing-review` **The Publishing setting governs every publish by
    authors.** Only the author or global `MANAGE_PLUGINS` publishes
    (`db/skill.py:ensure_can_edit_org_visibility`); an editor saves versions
    only. `db/plugin.py:publish_action` is the one place
    `Settings.plugin_publishing` (`OPEN`, `REQUIRES_REVIEW`, `OFF`) applies.
    It decides the outcome (`publish`, `review`, `off`) for
    `db/plugin.py:publish_or_request_review__no_commit`, where a failed
    settings read stops the publish, and for skill responses, which fail
    the same way: global `MANAGE_PLUGINS` publishes, and a member's publish
    of a plugin whose new or published version has a hook that Onyx runs
    (`PluginHook.supported`, read in one batched `get_versions_hooks` call)
    needs review also under `OPEN`. The access-change write path reads the
    setting and the hooks once for the set. A system write (`actor` None: community
    downgrade, approve) always publishes. Every publish path calls it: the access-change
    write path for a private plugin, `POST /plugins/{id}/publish` and
    approve. A save never moves `published_version_id`. Review state is the
    `plugin_review_request` table, one row per request: `PENDING`,
    `APPROVED`, `DENIED` (with the admin's optional `reason`) or
    `SUPERSEDED` (a newer request or a publish without review ended it).
    A publish without review by a user (a manager's publish, or a member's
    under `OPEN`) also writes a `PUBLISHED` row with no requester: it is the
    version's newest decision, so an earlier denial no longer hides it from
    viewers, and the activity list
    (`db/plugin.py:list_plugin_activity`) and the request lists skip it.
    A partial unique index allows one `PENDING` row per plugin. The newest
    row is the plugin's state (`db/plugin_access.py:review_state`): a
    `DENIED` row stands until a newer request or a publish of that version
    or a newer one, and `SkillResponse.denied_review` shows it to editors.
    A deny (`POST .../deny`, optional body `{reason}`) creates a
    `SKILL_REVIEW_DENIED` notification for the requester in the same
    transaction, linked to the versions of the skill or plugin page
    (`?tab=versions`). Approve and deny end the request with one UPDATE on
    its version and return CONFLICT when no pending request matches.
    A new skill created published and other publishes return CONFLICT on a
    clash. Requests
    (`GET /plugins/review-requests`, approve, deny) need global
    `MANAGE_PLUGINS`; the list shows the plugin author and the version's
    `created_at`, and the admin approves or denies from a view of the version
    preview. `GET /plugins/{id}/versions/{version_id}/changes` lists the
    paths an update adds, removes or modifies by the `file_manifest` SHA-256s
    (`backend/onyx/skills/bundle.py:diff_file_manifests`, through
    `backend/onyx/skills/content.py:read_version_manifest`,
    which opens the bundle only for a legacy version without a manifest).
    `.../file?path=` returns one file's text and the published version's text
    when it differs; the browser diffs them with the chat's
    `lib/timeline/components/bodies/DiffBody`. The browser never decides
    a publish: `SkillResponse.publish_action` carries the answer for each
    skill (the share dialog, Publish update, and bulk sharing, which words
    its notice by the answers of the private skills, mixed when some need
    review), and `SkillsList.publish_action` the answer for a new skill
    (`hooks/useUserSkills.ts`, read by `ShareSkillModal`). A blue dot marks a waiting request:
    `lib/skills/sharing.ts:awaitsReview` (the managers of the skill) for the
    skill page's Contents tab (`Tabs.Trigger` `marker`), and
    `useSkillReviewRequestCount` (global `MANAGE_PLUGINS`, same SWR key as the
    banner) for **Skills** in the admin sidebar. The Requests button of Admin
    Panel → Plugins shows the same count (`lib/skills/hooks.tsx:useReviewRequests`).
    The requests show in two places from one table, with a search over the
    name and the author, and one review dialog
    (`web/src/sections/skills/SkillReviewRequests.tsx:useReviewRequestsTable`):
    the banner and its dialog on the Skills pages, and the Requests page of
    Admin Panel → Plugins.
    The **Skill Publishing** card
    (`web/src/sections/skills/SkillPublishingCard.tsx`) also
    holds **Default Access**, saved with
    `PUT /plugins/organization-library/default-access`, and **Sharing**, saved
    as `plugin_sharing`. It is on the Policy page of Admin Panel → Plugins
    (`sections/plugins/PluginAdminPages.tsx:PluginPolicyPage`), which the
    Policy button of Admin Panel → Skills opens (`views/SkillsPage.tsx`).
    `plugin_usage` has one row for each day on which a user used a plugin
    in chat: a message picked one of its skills
    (`skills/chat.py:accept_picks`), or the agent read one
    (`SkillsReadTool`) or loaded one
    (`skills/chat.py:load_chat_skill_files`), both through
    `skills/chat.py:record_skill_use`.
    `skills/chat.py:record_plugin_uses` hands the write to one usage
    thread, so a chat turn does not wait for it or hold a second database
    connection. `write_plugin_uses` writes it there in a transaction of its
    own, in the tenant and for the UTC day that the caller claimed, with a
    2 second lock and statement timeout
    (`db/plugin.py:bound_plugin_usage_write`), and only logs a failure.
    Each process queues a use one time a day, holds at most
    `MAX_PENDING_PLUGIN_USES` queued uses and drops the rest, and on its
    first write of a day in a tenant removes the rows from before the
    period (`db/plugin.py:prune_plugin_uses__no_commit`).
    `GET /plugins/usage` (global `MANAGE_PLUGINS`) counts the users of the
    last 30 days (`db/plugin.py:plugin_user_counts`), only for the plugins
    of the caller's plugin list (`db/plugin_access.py:plugin_listed_for_user`,
    so not for another user's personal GitHub marketplace). A built-in has no
    plugin row, so it has no usage.
19. `chat-skills-one-definition` **Chat's skills have one definition and
    mentions are records.** Change which skills chat gets only in
    `db/skill.py:list_chat_skills`; the turn, the tools and the `/` picker all
    read it, and the web client does not decide which skills chat gets (the
    composer only limits a message to 20 picks, and hides deep-research in
    multi-model and incognito chats). A built-in is in a chat without the
    sandbox tools only when its provider sets `needs_sandbox=False`
    (`skills/built_in.py:_REGISTRY`). It gives one skill for each
    `plugin_skill` row of each version the sandbox loads; a SKILL.md read is
    keyed by version id and folder (`db/plugin.py:SkillKey`). When a loaded
    plugin needs an integration that is not on for the user, the catalog
    names it in one line
    (`tools/tool_implementations/skills/skill_tools.py:skills_catalog`). A skill
    mention is accepted only once, when its message is accepted
    (`skills/chat.py:accept_picks`), and stored as a record (type,
    name, version id, path) and a `<skill>` message with the cut SKILL.md and its
    token count (`chat_message.mentions` and the deferred
    `chat_message.skill_messages`, or the accepted input). Never parse message text for mentions, and do not resolve or read
    stored mentions again against the user's current skills, or old turns
    change their prompt and chips. API fields carry the record without the
    text. Load `skill_messages` only for model history
    (`db/chat.py:load_message_branch`). A content-free incognito row keeps the
    record and no skill message
    ([[chat-persistence#incognito-decision-per-field]]).
20. `plugin-upload` **An uploaded plugin never gives access to an
    integration.** `skills/plugin_bundle.py:read_plugin_bundle` reads the zip
    with the skill upload limits: `.claude-plugin/plugin.json`,
    `.codex-plugin/plugin.json` or `plugin.json`, at the root or in one
    folder; skills in `skills/<name>/SKILL.md` and in the folders that
    `skills` in plugin.json names (`declared_skill_folders`; for
    compatibility with Claude Code plugins they add to `skills/`); MCP servers in `.mcp.json` or
    `mcpServers`. Each `commands/**/<name>.md` becomes the skill
    `command-<name>` (`skills/plugin_commands.py`), so a skill and a
    command of one name get different names: the stored bundle gets a
    generated `onyx-commands/command-<name>/SKILL.md`, rebuilt on every read
    so a restored version reads the same. A second command file of one name,
    or a name over 64 characters, is cut to fit and gets a hex suffix from
    its path on its name and folder (`skills/naming.py:unique_names`, longer when
    that name is taken). The bundle refuses two skills of one name, command
    skills included (a skill named command-review next to
    the command file review.md), as
    `uq_plugin_skill_version_name` does. Onyx skips a command that uses
    `CLAUDE_PLUGIN_ROOT`, and all such commands of a plugin share one warning
    that names them (`skills/plugin_commands.py:command_skill_files`); each
    other skipped command has a warning of its own. The hook config
    (the bundle's hooks.json and plugin.json `hooks`, Claude Code hook spec) is
    read by `skills/plugin_hooks.py:read_plugin_hooks` into
    `plugin_version.hooks`: every entry, with `unsupported_reason` for one
    Onyx does not run (an event outside `SUPPORTED_HOOK_EVENTS`, a type other
    than `command`). `skills/hook_runtime.py` runs them:
    `active_plugin_hooks` takes the supported hooks of the plugins that are
    on for the user, at the version the user runs (turning a plugin on runs
    all its hooks, as in Claude Code), narrowed by the admin
    `Settings.plugin_hooks` (ALL, ORG_INSTALLED: published and Required or
    On by default, OFF; set in `SkillPublishingCard` on the Policy page of
    Admin Panel → Plugins). A share recipient runs the hooks of the version
    `version_user_runs` gives them (the current version), with no per-user
    pin or review of a new upload; others run the published version. The
    policy is the control. Under OPEN publishing,
    `publish_or_request_review__no_commit` still sends a version to review
    when it or the published version has a supported hook, because a hook
    runs any file of its plugin. `run_plugin_hooks` installs each
    plugin's files read-only as the `plugin.<id>.<version>` skill folder
    (`CLAUDE_PLUGIN_ROOT`) and runs the matching hooks at once through
    `HarnessSandbox.run_hook_command`. An integration action answers to
    `mcp__<server>__<action>` for each name a hook plugin's need gives its
    server, and always to `mcp__integration_<id>__<action>`
    (`integration_tool_names`; a need name that starts with `integration_<n>` is ignored). It refuses a plugin with no skill,
    command, supported hook or MCP server. A zip
    with only a SKILL.md stays a skill upload. A need stores the normalized
    URL (`utils/url.py:normalize_mcp_server_url`) and no integration id.
    Each viewer sees that URL, so a URL with a credential (user info, or a
    query or fragment value such as `api_key`), a `${VAR}` or a bad scheme is
    dropped; `url_problem` keeps the reason (`mcp_server_url_problem`) for the
    UI. `need_views` checks a saved URL again, so a version saved before a
    rule existed does not show it.
    `integrations/plugin_needs.py:need_views` matches it at read time against
    the integrations of `list_member_integrations(..., each_integration=True)`,
    which has a no-access row for each integration that the user cannot use, so such a need is
    `not_available`, and only a server with no integration is `not_added`. The match key
    (`integrations/integration_catalog.py:server_identity`, which wraps
    `utils/url.py:mcp_server_match_key` and gives a catalog product's URL and
    former URLs one key) drops the fragment and the `client` query parameter
    and keeps the other parameters, sorted, and
    an integration matches on its MCP `server_url` or on any URL a manager
    linked (`integration.extra_server_urls`, any kind).
    `integrations/service.py:_no_access_views` fills the server URLs and linked URLs
    of each no-access integration for the match only (`_match_urls`), so a
    group-limited integration is `no_access`; the member list never shows that
    URL. `_match_urls` puts a product of the integration's catalog entry that has
    no server row in `off_server_urls` at its catalog URL, so it counts as off. A need takes the member state of its match; with several
    matches, the one closest to usable (on, turn on, sign in, turned off,
    no access; `integrations/plugin_needs.py:_STATE_RANK`); among matches
    with the same state, one with a connected sign-in wins over one that is
    not connected or needs a reconnect, then one that the user can see
    (`MemberIntegration.listed`), then one that the user manages
    (`plugin_needs._closest_to_usable`, also for a product that is off). A
    match on an integration that the user cannot see (`listed` false: not
    in the member list and not managed by the user, set in
    `_no_access_views`) keeps the need's own name and no `integration_id`,
    with the reason no_access. The save
    (`server/features/skill/api.py:save_plugin_upload`) adds a version to a
    plugin with the same name that the user authored and that is not a skill:
    the user's uploads first, then the Organization library
    (`db/plugin.py:find_upload_target`). A new version of another user's
    plugin needs Upload New Version (`plugin_id`);
    `save_as_new` makes a new plugin. A new plugin takes the optional `name`
    form field, else the manifest name; the preview sets
    `target.name_taken` when "My uploads" already has it. A `plugin_id`
    form field (Upload New Version) binds the upload to that plugin
    (`_bound_upload_target`): the user must edit it
    (`fetch_editable_skill(..., any_plugin=True)`), a synced plugin is refused
    (`refuse_if_synced`), and the manifest name must be the plugin name or the
    plugin.json name of its current version (Save as New and ownership
    transfer rename only the plugin); another name is `INVALID_INPUT`. The save stores
    the bundle, then takes the user row lock and finds the target under it, so
    two uploads of one new name make one plugin with two versions. A new version
    keeps shares, publishing and user choices. An upload with the files and
    skill folders of the current version adds no version and returns
    `unchanged`. A new upload is saved on.
    `GET /plugins/{id}/preview?path=skills/<folder>` returns one skill's
    SKILL.md instructions and supporting files in the version the user runs
    (for a built-in, only a folder the built-in lists),
    and the plugin's skill page (`MemberPluginDetailPage`) opens those files
    through `GET /plugins/{id}/file`. `GET /plugins` marks each custom
    skill `member_visible`: false for one a global `MANAGE_PLUGINS` user sees
    only through that permission; the Customize lists leave those out. The description is the plugin.json description of the version
    the user runs (`db/plugin_access.py:load_plugin_access`), so a draft
    version does not show to the users who run the published one. Version
    preview and restore take a plugin version too: the preview adds `files`
    and `plugin` (manifest, skills, needs), and a restore adds a version from
    the old bundle (`db/skill.py:restore_plugin_version__no_commit`). Turning a
    plugin on (`PUT /plugins/{id}/enabled`, bulk enable, a new upload, and a
    new version of a plugin the user has on) turns
    on each needed integration in `turn_on` with a connected status, through
    `integrations/plugin_needs.py:turn_on_needed_integrations__no_commit`, and
    reloads the user's Craft sessions when one changed. Bulk enable does this
    one time for all the enabled plugins. An integration that the user lost
    access to after the read is skipped, so the enable does not fail.
    The on/off switch stays per plugin; a name clash only adds a suffix to
    the skills that clash.
21. `write-skill-limit` **A user's own write, other than a turn-off, never
    moves that user past 500 MB or 5,000 files of skills.** Limits are `skills/limits.py` constants. A
    user's total is the recorded size (`plugin_version.unpacked_size_bytes`,
    `file_count`) of the version the user runs, for each plugin on for the user
    that can run and has a skill that loads (`db/skill_limit.py:skill_usage_by_user`), plus the built-ins
    (`skills/built_in.py:built_in_skills_usage`, read once on first use).
    `db/skill_limit.py:check_skill_limit` takes the user row lock (`lock_user_skill_preferences`), measures the user
    before and after the write, and refuses an under -> over move with 413
    `SKILL_LIMIT_EXCEEDED` (`skill_limit`: `usage`, `max_bytes`, `max_files`).
    It covers toggle on, auto-enable of an upload, create (with its own share
    or publish, which can turn the skill on for the author), upload, import
    and editor create, and bundle save, restore and replace. A bundle save
    ingests with no lock; `db/skill.py:replace_skill_bundle` then takes the
    user lock and the plugin row, the toggle's order. Admin changes
    (settings, shares, Default access, publish, approve, transfer), app connect
    and group membership are never checked: the run-time rule and the admin
    banner handle a user they put past the limit. A user already over is not
    refused. A turn-off is never refused
    (`db/skill.py:set_skill_enabled_for_user`). Usage counts every runnable
    plugin with a skill, so `check_skill_limit` compares whole totals.
22. `runtime-skill-limit` **A chat VM loads a custom skill only when it fits in
    900 MB and 10,000 files.** `skills/skill_files.py:build_chat_skill_files` builds
    the files of one custom skill through `skills/skill_files.py:_assemble_skills`,
    which leaves out a skill past `SKILL_RUNTIME_MAX_BYTES` or
    `SKILL_RUNTIME_MAX_FILES`. A custom skill counts the larger of its
    recorded size and the bytes it sends after `${CLAUDE_SKILL_DIR}`
    resolution. A built-in skill loads its files from code
    (`_chat_built_in_skill_files`) and skips these limits.
    `GET /plugins/users-over-limit` (`MANAGE_PLUGINS`,
    `db/skill_limit.py:users_past_write_limit`) lists active users past the
    write limit with their usage. An SQL sum of enabled, not invalid plugins
    (`db/plugin_access.py:users_with_usage_past`) picks the candidates, and
    the per-user read then runs for those users only.
23. `github-marketplaces` **A GitHub marketplace sync writes one read or
    nothing.** A `plugin_marketplace` row of kind `github` keeps its
    `repository`, `folder` and `ref` ('' for none; one unique index for
    personal and one for company sources), its login user and its last sync.
    `skills/marketplace/provider.py:marketplace_config` reads them as a
    `GitHubMarketplaceConfig`. Skill responses add `marketplace` (id, name, kind,
    repository and `personal`) and `content_locked`. `skills/marketplace/reader.py:read_marketplace` reads
    `.claude-plugin/marketplace.json` (then `.agents/plugins/marketplace.json`)
    into entries; `skills/marketplace/reader.py:build_entries` builds them,
    one at a time, with `build_entry_bundle` through
    `skills/plugin_bundle.py:read_plugin_bundle`: the folder's plugin.json
    over the entry fields, or the entry fields alone; an entry `skills` list
    adds to plugin.json's `skills` folders, and the built plugin.json names
    them all; for an entry whose source is the marketplace root, the bundle
    keeps only those folders and the MCP files that the entry names. A
    `skills` folder that is missing or has no SKILL.md is a warning. A bad entry is blocked and the rest go on;
    `github`, `url` and `git-subdir` sources on github.com are fetched from
    their repository (`REMOTE_REPOSITORY_FETCH_WORKERS` at a time; a worker
    downloads and extracts one archive, and the calling thread builds and
    frees it). Besides the per-entry records below, a sync holds one batch:
    each fetch worker holds one compressed archive (up to
    `skills/ingest_from_github.py:GITHUB_ARCHIVE_MAX_BYTES`) and its extracted
    files (up to `_ARCHIVE_UNPACKED_MAX_BYTES`); other
    sources and hosts are not supported, with a reason that names the source
    kind or the host. `skills/ingest_from_github.py:read_repository_archive`
    keeps files, symbolic links (path to target) and, by escaped path with a
    reason, names or link targets that are not UTF-8 (`\xNN` per byte, a
    literal backslash doubled); names and link targets count toward
    `_ARCHIVE_UNPACKED_MAX_BYTES`. The repository-wide data has no verdicts:
    `copy_repository_paths` follows links (`cp -RL`) only from the paths one
    entry's bundle keeps (its whole folder; for a root entry of listed
    skills, the MCP paths that resolve to regular files
    (`repository_file_paths`) and the skill folders in each listed folder,
    which `listed_skill_paths` finds without reading other files, where a
    SKILL.md that resolves to a folder holds no skill; each listed folder
    counts once, and the listed folders and the names in them stop at
    `_ARCHIVE_MAX_FILES`, so links
    that list one large folder again cannot grow the work), so a link
    elsewhere in the repository never blocks an entry, but a link on the way
    to a kept path does. `first_repository_file` reads the first manifest
    candidate (`MARKETPLACE_MANIFEST_PATHS`, `PLUGIN_MANIFEST_PATHS`) that
    resolves to a regular file; a candidate that is missing, a folder, or a
    link that cannot be followed is skipped. The manifest choice, the
    SKILL.md check and the MCP paths share this rule
    (`skills/ingest_from_github.py:_regular_file`). The whole-folder copy leaves
    out every plugin.json candidate (the built plugin.json replaces them), so
    a link there never blocks. A kept path inside another adds nothing, but
    two links to one file are two copies, and each counts toward the bundle
    limits. The copy resolves each path one name at a
    time as a checkout does, so `..` after a link goes to the parent of the
    link's target, and it skips each file and link at a path that
    `skills/bundle.py:is_dropped_bundle_path` drops (ignored files, templates,
    `__pycache__`). A link that is empty or absolute, has a target longer than
    `_PATH_MAX_BYTES`, leaves the repository, points to nothing, points back
    to a folder that the copy is in (the folder stack of `cp -RL`), is part
    of a cycle, or would pass `_LINK_MAX_HOPS` links followed in one path
    resolution (nested and cached links included, as Linux `MAXSYMLINKS`)
    blocks the entry with a reason that names it. Each pending folder copy
    holds its ancestry as one frame of a shared `_LinkFrame` chain, so its
    memory does not grow with depth. The copy stops at the
    bundle limits (`DEFAULT_TOTAL_MAX_BYTES` for contents,
    `ZIP_DIRECTORY_MAX_BYTES` for the file list, where each copied file is a
    `ZIP_FILE_RECORD_BYTES` record plus its path, and each followed folder
    link is that record, its path and one more byte; `_PATH_MAX_BYTES` per
    path), and at more skipped dropped
    entries than `_ARCHIVE_MAX_FILES`, so link fan-out and long link
    chains cannot grow the work. An `mcpServers` path that leaves the plugin
    is skipped with a warning. `read_plugin_bundle` raises `NoSkillOrMcpServerError` for a
    bundle with no skill, command, supported hook or MCP server, which `build_entry_bundle` reports
    as blocked or not supported. `skills/marketplace/compare.py:needs_version` decides whether an
    entry needs a stored bundle, and `plan_marketplace_sync` decides the writes.
    A synced plugin has the name of its entry, and the plan matches plugins
    to entries by that name (unique per marketplace); the plugin.json name
    does not name it. An entry gets a version only when its file list or
    its skill folders changed (equal files can hold other skills when Onyx
    reads plugin.json differently); every gone entry deletes its plugin; a blocked entry keeps its
    plugin. "Is synced" is the marketplace kind (`db/plugin.py:is_synced`).
    `skills/marketplace/reader.py:build_entries` is the one entry generator
    of the sync and the preview. It yields each entry as it is built, so the
    caller holds one bundle, and yields a local or remote entry unbuilt when
    it deferred it. It reads local entries, then remote ones by repository,
    each in catalog order, within one `ReadBudget` (`max_bytes`, `seconds`).
    The caller gives a loader of its stored plugins with their file lists;
    the read loads them for each fetch batch, or for up to
    `LOCAL_COMPARE_BATCH` local entries, and drops them after the batch.
    A ready bundle that is new to its stored plugin
    (`needs_version`) costs its unpacked bytes plus a ZIP file record
    (`ZIP_FILE_RECORD_BYTES` and the path) for each file; one that the
    stored plugin holds comes back as a `ReadyEntry` without bytes. The read stops at the first
    bundle that would exceed `max_bytes`, or `seconds` after the `started`
    time that the caller gives: no later entry is built and no new fetch
    batch starts (a batch that started in time is built until
    `build_seconds`, if set), and every later local or remote entry is
    deferred.
    `skills/marketplace/sync.py:sync_marketplace` reads with `SYNC_BUDGET`
    (`skills/limits.py:SKILL_WRITE_MAX_BYTES`, `SYNC_MAX_SECONDS` less
    10 minutes, and a batch build that stops
    `SYNC_APPLY_RESERVE_SECONDS` before `SYNC_MAX_SECONDS` to leave time
    for the apply), all from the start of the run, so the
    marketplace download counts, and stores each new or changed bundle as it
    comes. For the whole catalog, the run holds the parsed entries, the
    results of the last run, the name and id of each plugin
    (`db/marketplace.py:synced_plugin_ids`), and one result per entry; these
    grow with the marketplace. It holds stored file lists
    (`get_synced_plugins`) for one batch at a time, and keeps only the
    result of an unchanged ready entry. Each stored bundle keeps a
    `ReadyEntry` with its file list and a `PluginVersionContent` with its
    skill text; `SKILL_WRITE_MAX_BYTES` bounds them per run, because the
    budget charges each file. A deferred entry, changed or not, is
    blocked with `SYNC_LIMIT` and keeps its plugin. The database is the only
    record of progress: every run writes its commit and one result per
    entry. A run that is not `full` keeps, unread, each entry whose stored
    result is from the same marketplace commit (`last_synced_revision`) and
    is not `SYNC_LIMIT` (a ready one also needs its plugin; one deleted
    between runs is read again); a remote entry that tracks a branch keeps it too, so
    a chain moves on. `plan_marketplace_sync` takes that
    `MarketplaceEntryResult` as it is and keeps its plugin; a kept ready entry
    whose plugin is gone needs a bundle that the run did not store.
    The beat entry `sync-due-marketplaces` (hourly,
    `enqueue_due_marketplace_syncs`) queues a `full` run for each
    GitHub marketplace whose last sync is older than
    the deployment's `MARKETPLACE_RESYNC_INTERVAL_HOURS` (default 24) and that
    is not syncing. Invalid values disable scheduled syncs. Onyx Lite has no
    worker for scheduled syncs. `request_marketplace_sync` (add, Sync now, login
    replacement, a GitHub push) also queues a `full` run. Add and login
    replacement also call `backend/onyx/server/features/skill/marketplace_api.py:_add_push_webhook` when the
    marketplace has no webhook: `utils/github.py:create_github_push_hook`
    creates a `push` webhook with the login's GitHub sign-in (`repo` scope;
    GitHub accepts only a repository admin) and stores `webhook_id` and the
    encrypted `webhook_secret`. A refusal stores nothing (`sync_on_push`
    false), and the timed sync goes on. The public route
    `POST /marketplaces/github-push/{tenant_id}/{marketplace_id}` checks the
    tenant, refuses a gated or read-only workspace (the API gate cannot see
    the workspace of this route), then `X-Hub-Signature-256` with the secret
    (`backend/onyx/skills/marketplace/push_webhook.py`), and syncs only for a `push` to the
    marketplace's ref (no ref or `HEAD`: the payload's default branch, never a
    tag). The body is capped at 25 MB. A push calls
    `backend/onyx/skills/marketplace/sync.py:request_marketplace_sync_after_push`,
    which also sets `marketplace_sync_rerun:{id}`. A run reads that key after
    it releases the lock. With the key set, the next run is `full` (a
    continuation too), and a run with no continuation queues one, even if the
    push queued a task: that task can find the lock held and quit. A push after
    the read sees no sync and queues one. A run that raises runs no push
    rerun. Before a delete,
    `backend/onyx/skills/marketplace/push_webhook.py:push_hook_cleanup` reads the hook
    and the login's GitHub authorization, because a user delete can remove
    that connection; the marketplace delete route and
    `backend/onyx/db/users.py:delete_user_from_db__no_commit` (personal
    marketplaces) delete the hook after the commit, best effort. Only budget continuations are not
    `full`. A `full` run makes every entry eligible for the read within
    `SYNC_BUDGET`, because a remote that tracks a branch can change at the
    same commit. `db/marketplace.py:apply_marketplace_sync__no_commit` then
    compares again under the marketplace row lock and writes all in one
    transaction. It loads the file lists only of the plugins with a stored
    bundle, and uses plugin names and ids for the other entries and for
    deletions. A change that the read did not store (a plugin deleted
    meanwhile) fails the sync with `MARKETPLACE_CHANGED_DURING_SYNC`. After
    the commit, a run queues the next run when it deferred at least one, but
    not all, of the local and remote entries it had to read
    (`0 < deferred < to_read`, `MarketplaceSyncResult.more_to_store`; entries
    that the manifest settled count in neither). A run that read none of
    them ends the chain, and its entries show `SYNC_LIMIT`. This includes a
    run whose only entries to read were in a fetch batch that finished past
    `build_seconds`, because that batch defers its entries. The next run, with `full=False`, is queued before the run
    releases the lock, so the marketplace reads as syncing between runs;
    `run_marketplace_sync` then sends it to a worker, or in Onyx Lite runs it
    in the same background task. Only the lock owner queues the next run. A
    failed send records `SYNC_CONTINUE_FAILED_ERROR` as `last_error`. A failed read of the marketplace
    repository only sets `last_error`; a remote repository that GitHub
    refuses blocks only its entries. Any failure before the commit deletes the stored
    bundles. One sync runs at a time per
    marketplace (cache lock `marketplace_sync:{id}`); a sync that finds the
    lock held does nothing. `skills/marketplace/sync.py:marketplace_syncing`
    is true while `marketplace_sync_queued:{id}` (`SYNC_QUEUED_SECONDS`, 5
    minutes, so a task that no worker takes stops blocking new requests; the
    task can still run later, up to its 1 hour expiry; a failed send deletes
    the key) or `marketplace_syncing:{id}` (lock TTL, 5 minutes) is
    set. The run deletes the running key only while it still holds the lock.
    A running sync extends the lock and the key between steps (read, each
    batch of other repositories, each entry, apply) and every
    `skills/marketplace/reader.py:HEARTBEAT_SECONDS` while a download runs on a worker. The first
    heartbeat past 30 minutes stops the sync with `SYNC_TIMEOUT_ERROR` as
    `last_error` (downloads in flight finish first, and the heartbeat goes
    on while they do, also after a failed download), and a killed worker frees the
    marketplace within 5 minutes. A run checks the lock again after the
    apply and before the commit; a run that lost it records nothing.
    `request_marketplace_sync` does nothing while `marketplace_syncing` is
    true, and the web turns Sync now off then. A sync whose lock expired writes nothing. A folder URL
    (`.../tree/<ref>/<folder>`) and `github.com/owner/repo` fill the ref and
    the folder. A personal add of a source that a company marketplace has is
    refused with CONFLICT. A missing branch and a missing repository give
    their own `last_error`. A remote repository downloads from codeload by
    its `sha`, its `ref` or `HEAD`, which does not count against GitHub's API
    limit; when a login exists, any repository that codeload refuses uses the
    logged-in `/tarball` API. The preview
    (`server/features/skill/marketplace_api.py:preview_marketplace`) reads only
    the marketplace repository: it calls `build_entries` with no adapter, so
    every remote entry is deferred unfetched, with `PREVIEW_BUDGET` and no
    current plugins. Its local entries get the statuses that a sync stores.
    Remote entries, and local ones past the budget, come back
    `CHECKED_DURING_SYNC` with what the marketplace file says about them. The web counts them with the ready
    entries in one "{name}: N plugins to add" line, with the badge Checked during sync.
    `utils/github.py:_with_github_retries`
    runs each whole GitHub operation (a lookup, or an archive download with
    its login fallback and body read) again after a transient failure: 429,
    500, 502, 503, 504, a rate-limited 403, a lost connection or an
    interrupted read. It runs an operation at most `GITHUB_MAX_RETRIES` + 1
    times and waits from Retry-After, the rate limit reset when no quota
    remains, or backoff, each with jitter and a floor. A rate limit with neither
    header, or one that asks for a wait over `GITHUB_RETRY_MAX_WAIT_SECONDS`,
    gives the rate-limit error at once; TLS failures and other 4xx answers
    are not retried. A failed anonymous request goes to the logged-in request
    at once when a login exists. A plugin
    with only agents, unsupported hooks or other parts Onyx does not run, as
    files or as plugin.json or entry keys (`skills/plugin_bundle.py:unused_parts`),
    is not supported with `SKILLS_AND_MCP_ONLY` and its `unused_parts`, which
    the preview and the stored sync results carry and the web names. The web translates `reason_code` and keeps
    `reason` as the fallback (`lib/marketplaces/hooks.ts:useMarketplaceCopy`).
    The detail endpoint and sync worker read saved entries with
    `MarketplaceEntryResult.from_stored`. An unknown reason code falls back
    to the saved reason text.
    `utils/github.py:github_rate_limited` puts GitHub's reset time in the
    error (`reset_at`), and a 422 for a ref that names no commit counts as
    not found. The preview says when the caller or the company already has
    the source (`db/marketplace.py:source_added_for`). `GitHubMarketplaceConfig` lowercases owner and repo, so the
    unique indexes catch a duplicate that differs only in case. Preview and
    create read the default branch first
    (`server/features/skill/marketplace_api.py:_source_config`) and fail when
    GitHub does not give it. A ref that names the default branch is stored as
    no ref, and `db/marketplace.py:_same_source` also matches a row saved with
    the default branch as its ref. Every JSON
    read in `skills/marketplace/reader.py` turns a `RecursionError` into a
    blocked entry or a failed read. Replace login needs no GitHub
    connection: the new login reads a public repository without one. It
    starts a sync, so it needs create:plugins as Sync now does
    (`server/features/skill/marketplace_api.py:replace_marketplace_login`). The Celery task
    `sync_marketplace` runs on the `sandbox` queue; Onyx Lite runs the sync
    in the API server after the response. Company plugins have no author and
    `published_version_id` follows each version;
    `db/plugin_access.py:seen_by_organization` makes the organization see
    them. A personal plugin belongs to the marketplace owner and starts off, as
    in Claude; the owner turns plugins on one at a time. `db/plugin.py:refuse_if_synced`
    refuses the edit view, content edits, uploads, restores, publishing, ownership transfer
    and delete of a synced plugin with "Change this plugin in GitHub.". A
    company plugin's shares and install settings still change. A personal
    plugin takes no user or group share and no install setting
    (`db/skill.py:_check_skill_access_change`), and a global plugin manager
    does not see or edit another user's personal plugins
    (`db/plugin_access.py:not_others_personal_marketplace`). `db/skill.py:may_delete_skill` takes
    `synced`, so `SkillResponse.can_delete` is false for a synced plugin. A user delete removes the user's personal
    marketplaces and their plugins (`db/users.py:delete_user_from_db__no_commit`
    returns a `UserDeleteCleanup`; after the commit, `finish_user_delete`
    deletes their bundle files).
    The routes are in
    `server/features/skill/marketplace_api.py`, under `/marketplaces`;
    they authorize before any GitHub call. The web client is
    `web/src/lib/marketplaces/` (`web/src/lib/marketplaces/hooks.ts` reads the list again every 3 s
    while a marketplace syncs, and refreshes the skill lists when a sync
    changes plugins).
24. `create-plugins-gate` **Each new plugin or skill needs `create:plugins`.**
    `db/plugin.py:create_plugin__no_commit` checks it, so upload, editor, bundles
    and chat authoring refuse; so do personal marketplace add, sync, Replace
    login and `create_synced_plugin__no_commit`. A new version needs no token. The token
    of the request must allow it too (`auth/permissions.py:request_token_allows`).
    Without the token, Manage marketplaces hides Add, Sync now and Replace
    login.
---

## Decisions

- **App lifecycle keeps skill settings.** Disconnecting an app turns it off
  for the user and deletes only the user's connection
  (`backend/onyx/integrations/access.py:set_member_on__no_commit`).
  Deleting an app keeps the skills of its plugins with their settings and
  choices.
---

## Known issues

- **A marketplace sync checks a plugin's shape, not its content.** The sync
  enforces archive size, file (`_ARCHIVE_MAX_FILES`, no folders) and entry (`_ARCHIVE_MAX_ENTRIES`) limits, path safety, the bundle limits
  and frontmatter rules. Nothing
  inspects the instructions or bundled scripts. A harmful skill is contained
  only by the sandbox and its egress proxy ([[craft-sandboxes]],
  [[sandbox-egress-proxy]]).

---

## Dependencies

- [[craft-sandboxes]]: the chat VM that `load_skill` installs skill files into.
- [[sandbox-egress-proxy]]: the connectable-apps list and action policy
  views.
- [[mcp-and-custom-tools]]: a GitHub marketplace preview uses the caller's
  connection to a GitHub integration from the catalog (`catalog_entry_of` of its
  server URLs is `github`), and
  a sync uses the login user's: the first GitHub integration from the catalog that the user has
  access to and a working connection for
  (`integrations/github_auth.py:github_authorization_for`, through
  `resolve_call_credentials`).
- [[authorization]]: `MANAGE_PLUGINS` and the scoped-manager group check
  (`assert_within_scope`).
- [[file-store-and-user-files]]: bundle blobs.

---

## Recipes

- `add-built-in-skill` **Add a built-in skill.** Copy `pptx`. List the current set with `ls backend/onyx/skills/builtin/`
  and the providers in `skills/built_in.py:_REGISTRY`. Import-time checks
  fail on a duplicate id, a missing source file, frontmatter whose `name`
  does not match the directory, or an agent definition that names an unknown
  tool. A built-in needs no row and no migration. Chat lists it only when its id is in
  `CHAT_BUILT_IN_SKILL_IDS`; copy `deep-research` for a skill of
  instructions alone that needs no sandbox.
- `add-skill-mutation-route` **Add a skill mutation route.** Copy `share_current_user_skill` in
  `server/features/skill/api.py`: check access, apply the change, then
  commit once. Chat reads the new state on its next load.
- `investigate-skill-missing` **Investigate "my skill is not in the sandbox".** Check the inputs of
  `list_runtime_skills_for_user` one at a time for that user: visibility,
  `load_user_plugin_states` (setting and choice), the skill names
  (`skills/naming.py:name_custom_skills`: another skill may keep the name,
  so this one has a 6-character suffix), `plugin_version.is_valid` of the
  version the user runs (`version_user_runs`).
  Then check that `skills/skill_files.py:build_chat_skill_files` returns files for
  it: a skill past the run-time caps loads nothing ([[#runtime-skill-limit]]).
- `test-skill-setup` **Set up skills for a test.** Use the integration manager
  `backend/tests/integration/common_utils/managers/skill.py`.

---

## Verification

- `backend/tests/unit/onyx/skills/` covers bundles, validation, rendering,
  the repository archive read and the marketplace reader and compare.
- `backend/tests/external_dependency_unit/craft/marketplace/` covers the
  marketplace sync, the task lock, the API, access and the content lock with
  a fake GitHub (`backend/tests/external_dependency_unit/craft/fake_github.py`).
- `backend/tests/external_dependency_unit/craft/` (the `test_skill*` files)
  covers visibility, the fileset and ownership.
  `backend/tests/external_dependency_unit/craft/test_skill_version_reads.py` covers the version each user runs (an
  organization-only user runs the published version, a share recipient the
  current one, also in a chat load), and that the editor, the preview and the
  list make no file store read for content stored in the database.
- `backend/tests/external_dependency_unit/db/test_plugin_constraints.py`
  covers the database rules of the plugin tables.
- `backend/tests/unit/onyx/skills/test_plugin_bundle.py` covers the plugin
  zip reader and `backend/tests/unit/onyx/utils/test_mcp_server_url.py` the
  URL rule. `backend/tests/external_dependency_unit/craft/test_plugin_upload.py`
  covers the save target, multi-skill run time and chat, need states, turn
  on and the chat line.
- `backend/tests/integration/tests/skills/` covers the API, bulk actions,
  import sharing and plugin version writes
  (`backend/tests/integration/tests/skills/test_skill_plugin_versions.py`),
  deleting a skill deletes every version bundle
  (`backend/tests/integration/tests/skills/test_skill_bundle_delete.py`),
  the version list, preview and restore
  (`backend/tests/integration/tests/skills/test_skill_version_api.py`), and
  publish, review and the Publishing setting
  (`backend/tests/integration/tests/skills/test_skill_publish_review.py`).
- By hand: edit a skill, then start a chat and load it. The agent must read
  the new text.
