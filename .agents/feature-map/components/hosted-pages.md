# Artifacts

> A user publishes an HTML file of a chat as an artifact with a permanent link (`/artifacts/{artifact_id}`), where its scripts run in an isolated frame and its owner shares it with users and groups as viewer, commenter or editor. This component owns the page record, its shares, comments, versions kept, saved data and data requests, the retention of unused pages, the admin list with hand-over, the agent's page tools and the web view.

**Verified against:** `578b688b22` (2026-12-29)
**Edition:** CE. EE adds the group shares and the audit events of the admin actions.

---

## User experience

Users see the feature as Artifacts and one of its pages as a published
artifact. The code keeps `hosted_page`, `host_page` and `pages`, and "host"
below is the code word for publish.

- **A user** asks for a page in a chat that has the sandbox tools, such as a
  dashboard. The agent builds the file with the `artifact` built-in skill
  and hosts it. The user can also host an HTML file of the chat with Open as
  published artifact in the output panel. The page gets a link that shows its newest
  version, whether or not the owner's sandbox runs.
- **The owner** shares the page with users, and on the Enterprise tier with
  user groups, each as viewer, commenter or editor. Each change in the share
  dialog applies at once. The owner deletes the artifact with Delete, which
  removes the shares, the comments, the saved data and the data requests, and
  keeps the file in the chat.
- **A reader** opens the link after a sign-in. Onyx shows the page's name
  above the frame, with Refresh, the time of the shown version, Comments and
  a menu. A user with no share sees the same not-available state as for no
  page, except a full admin, who reads every page as a viewer. A viewer reads the comments, a commenter also writes and resolves
  them, and an editor also publishes a version from a chat of their own and
  changes the saved data. A role that the owner changes, and a newer
  version, reach an open page when its reader comes back to the tab.
- **A user** finds their own pages and the pages that are shared with them
  in the sidebar's search menu, by title or file name. In a chat with the sandbox tools, the
  agent searches and reads the newest version of a page that is shared with
  the user, and cannot change it there.
- **A page** keeps saved data that every reader sees, and writes it only
  after its user acts in it. It reads live data through data requests: read
  actions of integrations with fixed arguments, which the publisher approves
  on a card in the chat. A request runs on the own login of the reader who
  has the page open. Before the first one, Onyx asks that reader to connect
  the page's apps and to allow its list. A request that the reader did not
  allow or cannot run stops, and the page shows a message in place of the
  data.
- **An automation** names one page and refreshes it on its schedule
  ([[craft-scheduled-tasks]] "Published artifact").
- **An unused page** is deleted after the retention period. The owner gets a
  notification a week before, and an open keeps the page.
- **An admin** has three settings on the Artifacts page of the admin
  panel: the switch for published artifacts and the switch for data requests,
  both on until an admin turns them off, and the retention period. The admin
  lists the pages of every user, removes a share, deletes a page and hands a
  page to a new owner, also while published artifacts are off. A row of the
  list opens its page: a full admin reads every page as a viewer.
- **Operators.** A deployment without background workers (Onyx Lite) opens
  pages and runs the retention, and it runs no automation. A chat without the
  sandbox tools gets no page tools. Community Edition shares with users only
  and writes no audit event.

The customer docs are `documentation/overview/core_features/artifacts.mdx`
for users and `documentation/admins/managing_features/artifacts.mdx` for
admins.

---

## Scope

This component owns the page record and what hangs on it: the shares and
roles, the comments, the saved data, the data requests with their rule, run
and kept results, the open record and the retention of unused pages and old
versions, the admin list with its delete, share removal and hand-over, the
agent's page tools, the two feature switches, and the web view of a page with
its share dialog, comments panel, shared list and the frame's calls for data.

Neighbours own the rest:
- [[file-store-and-user-files]]: the artifact and its versions, their files,
  the publish and delete of a published file, and published file search.
- [[chat-frontend]]: the output panel, the static HTML preview, the frame
  card that also runs chat visuals, and the frame's bridge script.
- [[code-execution]]: the sandbox tools that the page tools sit beside, and
  the VM that builds a page.
- [[skills]]: the `artifact` built-in skill and when a chat gets it.
- [[craft-scheduled-tasks]]: the automation that names a page, its run
  outcome and its pause when the page is gone.
- [[mcp-and-custom-tools]]: integrations, their action policies and the call
  of one action.
- [[chat-preferences]]: the workspace `Settings` store. The controls for the
  three settings are on this component's admin page, not on Chat Preferences.
- [[billing]]: the Community downgrade, which removes group shares.

---

## Architecture

```
chat turn with sandbox tools             chat/process_message.py (ChatTurnSetup.host_page)
  host_page / publish_page_version       tools/tool_implementations/sandbox/page_tools.py:build_page_tools
  copy_page, read_page_data,             tools/tool_implementations/sandbox/page_data_tools.py
  write_page_data
automation run with a page               publish_page in place of host_page
/artifacts/{artifact_id} (web)           web/src/sections/hosted-pages/HostedPage.tsx
  GET /chat/pages/{id}                   server/query_and_chat/chat_backend.py:get_hosted_page
  frame messages -> Onyx page -> routes  web/src/sections/chat/WidgetCard.tsx
    saved data                           db/hosted_page_data.py
    data request run                     integrations/page_requests.py:run_page_request
check_for_unused_hosted_pages (beat)     background/celery/tasks/hosted_pages/tasks.py
  without workers: the API's poller      background/periodic_poller.py:_run_hosted_page_retention
/admin/artifacts (settings and list)     web/src/views/admin/HostedPagesPage.tsx
```

**Settings.** `server/settings/models.py:Settings` holds the three settings:
`hosted_pages_enabled`, `hosted_page_data_requests_enabled` and
`hosted_page_retention_days`. Both switches default to on, so a deployment
whose stored record has no value for them has published artifacts and data
requests, and a stored false stays false. Code reads the switches through
`server/settings/store.py:load_hosted_pages_enabled` and
`load_page_data_requests_enabled`, which answer off when the settings cannot
be read ([[#page-switches-fail-closed]]). The web reads the same fields from
the settings response (`web/src/lib/settings/types.ts`). The admin page
(`web/src/views/admin/HostedPagesPage.tsx:HostedPageSettings`) holds the
controls. It shows the retention period and the Data Requests switch only
while published artifacts are on, and each control saves only its own field.
`web/src/views/admin/ChatPreferencesPage.tsx` has no control for them. The
labels of the controls stay under the i18n key
`admin.chatPreferences.hostedPages`.

**Data model.** `db/models.py:HostedPage` is one row per hosted artifact,
keyed on the artifact's id, and it cascades from the artifact.
`HostedPage__User` and `HostedPage__UserGroup` are the shares,
`HostedPageComment` the comments, `HostedPageData` the saved data and
`HostedPageRequest` the data requests of each version, and
`HostedPageRequestApproval` each user's approval of a page's list. The migrations are in
`backend/alembic/versions/`:
`backend/alembic/versions/9101e8e07fae_add_hosted_page.py` is the first, and
`git ls-files 'backend/alembic/versions/*hosted_page*'` lists the others. Two
more belong to the feature:
`backend/alembic/versions/6f10c49a9fcd_add_scheduled_task_page.py` and
`backend/alembic/versions/a7ecf3d2ecf0_add_chat_artifact_version_published_by.py`.

**Published artifacts.** The owner of a chat can host an HTML published file as a
page: `PUT` and `DELETE /chat/artifacts/{artifact_id}/page`
(`server/query_and_chat/chat_backend.py:host_chat_artifact_as_page`,
`stop_hosting_chat_artifact`)
add and remove its `hosted_page` row (`backend/onyx/db/hosted_page.py`), which cascades
from the artifact. The file's name must end in `html` or `htm`, and its newest
version must be at most `HOSTED_PAGE_MAX_BYTES` bytes
(`backend/onyx/db/hosted_page.py:host_own_chat_artifact__no_commit` holds these checks).
The chat agent hosts a page that it built through the same function, for a
file of the turn's chat only: a turn with the sandbox tools gets the
`host_page` tool
(`tools/tool_implementations/sandbox/page_tools.py:HostPageTool`) when the
setting was on as it began (`ChatTurnSetup.host_page`), and a call reads the
setting again. A run of an automation that began with a page
(`scheduled_task_run.page_id`, kept at the run's start) gets `publish_page` in
its place, whatever page the automation names later. The tool takes the artifact ID that a publish returned. Its
row in the chat is
`web/src/lib/timeline/chat/renderers/sandbox/HostPageToolRenderer.tsx`, and
the message reads the panel's hosted state again
(`web/src/lib/hostedPages/hooks.ts:useRefreshHostedPages`).
`GET /chat/pages/{artifact_id}`
(`get_hosted_page`) gives the newest version's HTML, the owner's email and
the reader's role to the owner, to a user that the page is shared with and to
a full admin, with `Cache-Control: private, no-store`, and checks the size again. Only the
owner gets the chat's id, because the id alone opens a chat that is shared by
link.
`GET /chat/artifacts/{artifact_id}/page`
(`get_hosted_page_state`) tells the owner whether the artifact is hosted. All
four answer `FEATURE_DISABLED` while
the admin setting `hosted_pages_enabled` is off
(`backend/onyx/db/hosted_page.py:require_hosted_pages`), and 404
for an artifact that the user cannot open. "The web app" below has the page's
view and the action that hosts a file.

A page starts private. Its owner shares it with users, and on the Enterprise
tier with user groups, each as `VIEWER`, `COMMENTER` or `EDITOR`
(`db/enums.py:HostedPageRole`, tables `hosted_page__user` and
`hosted_page__user_group`). Each of these roles opens the page and reads its
comments. A `COMMENTER` and an `EDITOR` also write and resolve comments, and
an `EDITOR` also publishes versions of the page.
`backend/onyx/db/hosted_page.py:get_hosted_page_role` gives a user's role: `OWNER` for the
owner, else the highest role of the user's own share and of the shares of
the user's groups, else none. It also gives none for an artifact that is not
hosted, for a page of a deleted chat, and while the setting is off. The
routes that a reader calls (`get_hosted_page`, `record_hosted_page_open` and
the comment routes) read the role on each call ([[#page-reader-check]]). The owner manages the
shares under `/chat/pages/{artifact_id}/shares`: `GET`
(`list_hosted_page_shares`) lists the users by email and the groups by name,
never a group's members, and `PUT` and `DELETE` on `.../users/{user_id}` and
`.../groups/{group_id}` set and remove one share. There, any other reader of
the page gets `INSUFFICIENT_PERMISSIONS`. The Enterprise function
`backend/ee/onyx/db/hosted_page.py:set_page_group_share__no_commit` writes a
group share. It refuses below the Enterprise tier and for a default group.
It also refuses a group that the group picker
(`GET /manage/user-groups/minimal`) does not give the owner. An owner picks
from the groups that they are in. An admin and an organization-wide skill or
action manager pick from every group
(`backend/ee/onyx/db/user_group.py:picks_from_every_user_group`). That
refusal is the same 404 as for no group, so a share cannot show the name of
a group of other users.
The Community function of the same name in `backend/onyx/db/hosted_page.py` refuses every
call with `FEATURE_NOT_AVAILABLE` ([[editions-and-gating]]).
`GET /chat/shared-pages` (`list_shared_hosted_pages`) lists the pages of other
users that are shared with the user, each with the user's highest role. The
share rows cascade from the `hosted_page` row, from the user and from the
group, so a stop of the hosting and a delete of the page, the user or the
group remove them. The Community downgrade deletes every group share and
makes no page public ([[billing]]). A share of a page is no share of its chat
or of its file, and a share of the chat is no share of the page. A new share
sends no notification. "The web app" below has the share dialog and the list of
shared pages.

Who can publish a version of a page is one function,
`backend/onyx/db/hosted_page.py:user_can_edit_hosted_page`: the user whose role on the
page is OWNER or EDITOR (`get_hosted_page_role`), and nobody while hosted
pages are off. `publish_page`
(`tools/tool_implementations/sandbox/artifact_operations.py`) is the publish
of a page: a file of the VM as the page's next version, of at most
`HOSTED_PAGE_MAX_BYTES` bytes. The caller names the version that the file
was built from, and a newer version refuses the publish. It asks only that
function about the user, so it does not need the page to be in the user's
own chat, as a replace does. It asks again in the transaction of the save
(`db/chat.py:save_chat_artifact`, `check`), before the version check, so a
share that ends while the VM works publishes nothing and the refusal names
no version. Its callers are the tool of an automation run
with a page ([[craft-scheduled-tasks]] "Published artifact") and the
`publish_page_version` tool
(`tools/tool_implementations/sandbox/page_tools.py:PublishPageVersionTool`),
which a chat with the `host_page` tool gets and which takes the page's ID.
The `copy_page` tool (`CopyPageTool`,
`tools/tool_implementations/sandbox/artifact_operations.py:copy_page`)
writes the newest version of a page that the user can edit into the VM, at
`pages/<page id>/<the page's file name>` of the working directory: the
tools that copy or change a user's published files reach only the user's
own chats ([[#shared-page-search-and-read-only]]). A second copy of a page
replaces the first.

An editor's version is a version of the owner's artifact. Its file is in the
owner's chat, and the owner's chat, file list and deletes own it. The
editor's chat holds no file of it, because a file there would name the
owner's chat and stay readable after the share ends. Every page publish
ends the publish card with the page's version and link
(`tools/tool_implementations/sandbox/page_tools.py:_publish_result`,
`PublishedFiles.page`, `PublishFilesEnd.page`), with the file for the owner
and with no file for an editor. So a delete of
the editor's chat or account, or the end of the share, changes nothing on
the page. Each version records its publisher
(`chat_artifact_version.published_by`, with no foreign key), and
`get_hosted_page` gives the email of the newest version's publisher. Each
page publish calls
`backend/onyx/db/hosted_page.py:note_page_version_published` with the page,
the publisher and the old and new version. It notifies the owner
(`NotificationType.HOSTED_PAGE_REQUESTS_CHANGED`) when another user's
version has other data requests than the version before it. `publish_page_version`
takes `data_requests` as `host_page` does, with the same publish card, and
stores the approved list for the new version after the file's publish. Its
own action is `onyx:pages.publish_version`. Sharing, the stop of the hosting, the file's restore and
delete, and the chat stay the owner's: those routes and tools read the
owner's chat, not the role.

`select_editable_hosted_pages` is `select_hosted_pages` for the pages that a
user can edit, and it does not read the setting.
`select_pages_kept_by_automations` is the same with each group share as its
row has it, whatever the tier: the automation checks use it for a page that
is gone, so a tier that reads wrong for a time pauses no automation. `GET /chat/pages?page_num=0&page_size=25`
(`list_editable_hosted_pages`, `list_pages_editable_by_user`) lists the
published artifacts that the user can edit, each with its owner's email and the
user's role, paged as the shared list is, for the page picker of the
automation form.

A comment is plain text on the page as a whole (table `hosted_page_comment`,
routes under `/chat/pages/{artifact_id}/comments`). Its row cascades from the
`hosted_page` row and names no version, so a new version keeps the comments,
and a stop of the hosting and each delete of the page remove them. Every user who
can open the page reads the comments, newest first
(`server/query_and_chat/chat_backend.py:list_hosted_page_comments`). The list
holds only the open comments unless the request sets `include_resolved`.
`total_items` counts the comments that the request lists, and
`resolved_items` counts the resolved comments of the page in both cases
(`backend/onyx/server/query_and_chat/models.py:HostedPageCommentList`,
`backend/onyx/db/hosted_page.py:list_page_comments`). A
commenter, an editor and the owner add a comment and resolve or reopen one
(`_require_page_commenter`), and a viewer gets `INSUFFICIENT_PERMISSIONS`. A
resolve records the user and the time, and a second resolve keeps the first
record (`backend/onyx/db/hosted_page.py:resolve_page_comment__no_commit`).
Only a comment's author and the page's owner delete it
(`backend/onyx/db/hosted_page.py:delete_page_comment__no_commit`), and each
comment in the list says whether its reader may (`can_delete`). A comment has
no edit, no reply and no notification. The request model strips the text and
limits it to
`backend/onyx/server/query_and_chat/models.py:HOSTED_PAGE_COMMENT_MAX_CHARS`.
A page holds at most `HOSTED_PAGE_MAX_COMMENTS` comments
(`backend/onyx/db/hosted_page.py:add_page_comment__no_commit` answers
`CONFLICT` for one more).
A delete of a user's account keeps the user's comments on the pages of other
users, with no author, and keeps a resolve by that user with no resolver. A
read or a write of comments is no open of the page. The page's own code gets
no comment ([[#page-comments-outside-frame]]).

An unused page is deleted. The web app reports an open when it starts to
run a page, in the page's own view and in a chat's file tab
(`POST /chat/pages/{artifact_id}/open`,
`server/query_and_chat/chat_backend.py:record_hosted_page_open`), and the
server records it at most once an hour
(`backend/onyx/db/hosted_page.py:record_page_open__no_commit`). A read of the page is not
an open. An open by a user that the page is shared with counts as one, an
admin read counts as none, and the warning goes to the owner only. The task
`background/celery/tasks/hosted_pages/tasks.py:check_for_unused_hosted_pages`
starts a warning week for each page that nobody opened for the retention
period less a week, and notifies the page's owner
(`notify_page_owner__no_commit`, `NotificationType.HOSTED_PAGE_EXPIRING`,
with a link to the page). After the week it deletes the page's artifact with
every version (`db/chat.py:delete_chat_artifact`), one page at a time. The
delete checks under its own lock that the page is still due (`only_if`,
`lock_hosted_page_due_for_delete`), so an open or a stop of the hosting that
comes first keeps the file, and one that comes after waits and finds no
page. A failed delete changes nothing for the page, and the next run tries
again. The task deletes only a page whose owner has the notification. An open or a stop of the hosting ends the warning at
once. Each run ends the warning of a page that a longer period made not due
and of a page whose chat was deleted, and it removes the notification of a
page that has no warning or is gone. A warning lapses when no run deleted
the page within two days after its week (the workers were down, the tenant
was paused, or the delete failed), and the page gets a new week. While
published artifacts are off, the task ends every warning and deletes nothing. It
does nothing while the settings cannot be read. A page of a deleted chat
gets no warning, so this task does not delete it. The period is the setting
`hosted_page_retention_days` (90 by default), which an admin selects on the
admin page `/admin/artifacts` while published artifacts are on
(`web/src/views/admin/HostedPagesPage.tsx:HostedPageSettings`). The same task deletes the
versions of a published artifact past its newest 20
(`backend/onyx/db/hosted_page.py:HOSTED_PAGE_KEPT_VERSIONS`, `get_old_page_version_files`),
with `db/chat.py:delete_chat_artifact_files`. A file that is not hosted keeps
every version. The step lists the versions once a run and takes no lock, so
a file whose hosting stops during a run can still lose the versions that the
run listed. A deployment without
background workers runs the same task each hour from the API server's poller
(`background/periodic_poller.py:_run_hosted_page_retention`,
[[background-jobs]]), with the warning, the delete and the version cleanup.

An admin sees the published artifacts of every user and can delete one: the
admin page `/admin/artifacts` (`web/src/views/admin/HostedPagesPage.tsx`),
which is the route `web/src/lib/admin-routes.ts:ADMIN_ROUTES.ARTIFACTS` in
the sidebar section Apps and Artifacts, shows the settings and then the
list, also while the setting is off. The list reads `GET /chat/admin/pages` in
batches (`backend/onyx/db/hosted_page.py:list_hosted_pages`: pages of chats that are not
deleted, with their owner, shares and newest available version) and pages,
sorts and searches in the browser. `DELETE /chat/admin/pages/{artifact_id}`
deletes a page of that list: the artifact with every version, under the
lock that the retention task takes
(`backend/onyx/db/hosted_page.py:lock_hosted_page_for_delete__no_commit`, which also
removes the expiry warning in the delete's transaction). It emits the audit
event `hosted_page.delete` with the page's name and owner
([[observability]]).
`DELETE /chat/admin/pages/{artifact_id}/shares/users/{user_id}` and
`.../shares/groups/{group_id}` remove one share of a page of that list and
emit `hosted_page.share_remove` with the page's name and owner and the
user's email or the group's name. The list names the first share of each
page and counts the others, a group by its name, and their menu removes one
after a confirmation.
These routes need full admin access and answer while published artifacts are off.
A full admin with no role of a page reads it as a viewer
(`server/query_and_chat/chat_backend.py:_page_for_reader`,
`HostedPageForReader.admin_read`): every route of a reader answers, so the
admin sees the file, the comments and the saved data, runs the data requests
on the admin's own login, and pins or duplicates the page. The right is no
role of the page (`backend/onyx/db/hosted_page.py:get_hosted_page_role` gives
None), so the admin's own lists, search and agent tools do not have the
page, except the admin's pins
(`list_pinned_hosted_pages` with `opens_every_page`). `_page_for_reader`
emits `hosted_page.admin_open` with the page's name and owner for such a
read on every route of a reader, one event for each admin and page in the
dedup window. The admin's look is no open: `record_hosted_page_open`
records nothing for it, so it does not keep an unused page. The view names
the owner and says that it is an admin's view
(`HostedPageView.admin_read`). A row of the
admin's list (`views/admin/HostedPagesPage.tsx`) opens its page while
published artifacts are on.

A published artifact has saved data: a store of named JSON values in
`hosted_page_data`, keyed on the `hosted_page` row and not on a version, so a
new version keeps it and every delete of the page or stop of its hosting
removes it through the foreign key. `GET /chat/pages/{artifact_id}/data`
lists the names with each value's revision and size, without the values,
and `GET`, `PUT` and `DELETE /chat/pages/{artifact_id}/data/{name}` read,
write and delete one value (`server/query_and_chat/chat_backend.py:list_hosted_page_data`,
`get_hosted_page_data`, `write_hosted_page_data`, `delete_hosted_page_data`).
Each route resolves the page through one helper. The reads use
`_page_for_reader`, the share check of every reader route, so the owner, a
user with a share and a full admin read, and any other user gets `NOT_FOUND`. The
changes use `_page_for_writer`, which adds
`backend/onyx/db/hosted_page.py:user_can_edit_hosted_page`: a user who can open a page
but not edit it gets `INSUFFICIENT_PERMISSIONS` from a change. A write names the revision that its writer read, null for a
new name, and a delete names one too. `db/hosted_page_data.py:write_page_data__no_commit`
and `delete_page_data__no_commit` refuse any other revision with `CONFLICT`.
A delete of a name that has no value changes nothing and is not refused,
whatever revision it names.
Each change first raises `hosted_page.data_revision`, which locks the page's
row and gives the change its revision. So the changes of one page run one at
a time, the limits hold under concurrent writes, and a name that is deleted
and saved again never gets a revision that it had before. A new `hosted_page`
row starts the count at its time in microseconds, so a file whose hosting
stopped and started again repeats no revision of its old store either. A
refused change is rolled back with its revision. The limits are 5 MiB of JSON text for one
value, 100 MiB and 1000 names for one page
(`HOSTED_PAGE_DATA_VALUE_MAX_BYTES`, `HOSTED_PAGE_DATA_MAX_BYTES`,
`HOSTED_PAGE_DATA_MAX_NAMES`), each refused with `PAYLOAD_TOO_LARGE`, and
the write route refuses a larger body before it reads it
(`server/utils.py:bounded_body_route`). A value has at most 64 levels of
lists and objects (`HOSTED_PAGE_DATA_MAX_DEPTH`). A name is one path
segment: 1 to 128
letters, digits and `. _ : -` after a first letter or digit. A value is
stored as JSON text with its size beside it, so the page's total needs no
read of the values, and each write records its user in `updated_by`. No
route returns that user. A turn that has the `host_page` tool also has
`read_page_data` and `write_page_data`
(`tools/tool_implementations/sandbox/page_data_tools.py`), for a published artifact
that the turn's user can edit. They call the same functions, so the agent's
write follows the revision rule, and an automation writes as its owner.
The chat of an automation run with a page has them beside `publish_page`,
for that page only, and a write there makes the run a success
([[craft-scheduled-tasks]]). A code mode program can pass at most 256 KiB of arguments to a write, and the write tool refuses a larger value from any call (`TOO_LARGE_ERROR`). The
open page reaches the routes only through the Onyx page around its frame
("The web app" below). A stop of the hosting deletes the saved data with the
`hosted_page` row. The confirmation of the stop and the customer docs warn
of it.

**The artifact's menu.** A user who can open an artifact pins it for
themself: `PUT` and `DELETE /chat/pages/{artifact_id}/pin` add and remove a
row of `user__pinned_hosted_page` (`db/models.py:User__PinnedHostedPage`),
and `GET /chat/pinned-pages` (`backend/onyx/db/hosted_page.py:list_pinned_hosted_pages`)
lists the pins of artifacts that the user can still open, earliest pin
first, for the top of Recents in the sidebar
(`web/src/sections/sidebar/PinnedRows.tsx`), where a row can also remove its
pin. Those rows also hold the user's pinned chats ([[chat-frontend]]) and
sort both kinds together, newest pin first, whatever order the route gives. A pin stays when the access
goes, and the list leaves it out. `PUT /chat/pages/{artifact_id}/details`
lets the owner set the title of the newest version
(`db/chat.py:set_chat_artifact_title`), which leaves `updated_at` alone.
`POST /chat/pages/{artifact_id}/duplicate`
(`backend/onyx/db/hosted_page.py:duplicate_page_for_user`) gives a user who can open the
artifact a copy of the newest version in a new chat of their own, hosted,
with no shares, comments, pins or saved data. The copy has the path of the
same file in its own chat (`published_path`), so a publish of that file
there adds a version to the copy. The copy has the data requests of the
source and no approval, so Onyx asks each reader of the copy, its owner too. The owner alone has
the version history: `GET /chat/pages/{artifact_id}/versions` lists the kept
versions, `GET /chat/pages/{artifact_id}?version=N` serves one, and
`POST /chat/pages/{artifact_id}/versions/{version}/restore` publishes it as
the next version through the save of a publish
(`backend/onyx/db/hosted_page.py:restore_page_version`). An earlier version on screen
runs no data request, and its saved data is read-only. Export downloads the
HTML on screen.

**Finding a page.** `GET /chat/page-search`
(`server/query_and_chat/chat_backend.py:search_hosted_pages_of_user`,
`backend/onyx/db/hosted_page.py:search_hosted_pages`) gives the user's own
pages and the pages that are shared with the user
(`backend/onyx/db/hosted_page.py:_user_can_open`), latest change first. A
query matches a part of the title or of the file name, and no query gives
the most recent pages. It reads no content and no search index. The
sidebar's search menu (`web/src/sections/sidebar/ChatSearchCommandMenu.tsx`,
`web/src/lib/hostedPages/hooks.ts:useHostedPageSearch`) shows the results
beside the chats while `hosted_pages_enabled` is on, and a pick opens the
page's link. The web app has no other list of a user's own pages:
`GET /chat/shared-pages` has only the pages of other users, and
`GET /chat/pages` serves the page picker of the automation form.

The agent's library search, read and find
(`tools/tool_implementations/sandbox/artifact_operations.py:search_artifacts`,
`_published_texts`) also reach a page of another user that is shared with
the turn's user, with any role.
`backend/onyx/db/hosted_page.py:get_shared_page_ids` gives the ids, none
while published artifacts are off, and `db/chat.py:_reachable_artifact` adds
them to the scope of the user's own published files. Such a result has the
owner's email (`shared_by`), the page's own link
(`tools/tool_implementations/sandbox/models.py:shared_artifact_url`) and no
chat id or chat title. The tool text
(`backend/onyx/prompts/sandbox_tools.py`) tells the model to say whose page
it is ([[#shared-page-search-and-read-only]]).

**Page data requests.** A published artifact can have data requests: read actions
of integrations with fixed arguments. The page asks for one by its name, and
it runs on the login of the user who has the page open, never on another
user's. `hosted_page_request` holds
the list of each version (`db/hosted_page_request.py`): the action, the
arguments, and a digest of what a call of the action sends
(`integrations/page_requests.py:definition_hash`). Its columns `owner_id`,
`connection_id` and `connection_enabled_at` have no mapping and no reader,
and wait for their drop in `backend/alembic/pending/`.
`integrations/page_requests.py:page_request_problem` is the one rule, asked
for the user whose login would make the call: the
action is available and marked as a read, the user has
access to the integration and has it on, the policy function gives Allow with
nobody to ask (`integrations/policy.py:resolve_action_policies`), and the
user's sign-in resolves. The user approves the page's list one time and not
each run, so the user's saved Always allow does not count, as
for a scheduled task, and an admin's Ask stops a request. The user's own Ask
or Blocked stops it too. A publish
asks it for the publisher with no digest. A run and a review ask it with the stored digest, so a request also
stops when its action is not what the publish saw.
A stop from a rule, from lost access or from a missing sign-in ends when its cause ends. A digest that
differs needs a new publish. `PageRequestStopCause` names each cause.
A user approves a list, not a request: `hosted_page_request_approval` has one
row for each user and page with `integrations/page_requests.py:approval_hash`
of what the user approved. The digest covers who published the newest
version, and the name, action, arguments and definition digest of each
request on an integration that the user has access to
(`_shown_requests`). A run with no row, or with another digest, is stopped
with `not_approved`. So a publish of another list asks every other user
again, a version that another user publishes asks each user again, a grant
of access to another app of the list asks that user again, and a new
version by the same publisher, which copies the list, asks nobody. The row hangs on `hosted_page`, so a stop of the hosting removes it.
The agent publishes a list with the `data_requests` argument of `host_page`,
or of `publish_page_version`
(`tools/tool_implementations/sandbox/page_tools.py:PublishPageVersionTool`)
for a new version of a page that the user can edit.
The argument is the whole list: an empty list removes every request, and no
argument keeps the list. A call that names the list that the page has, each
request with its action as the publish saw it, changes nothing and asks
nothing, also of a publisher who cannot use the app
(`integrations/page_requests.py:_has_list`). Any other list is checked on
the publisher's login and
waits for the user's approval under the built-in action
`onyx:pages.data_requests`, which always asks
(`integrations/models.py:ALWAYS_ASK_BUILTIN_ACTIONS`): no Auto approval and no
chat grant covers it, and a run with nobody to ask is refused. A turn that
runs without asking (`ApprovalMode.RUN_WITHOUT_ASKING`, evals) hosts the page
or publishes the version, and publishes no new list: the page keeps the list that it has, and the
tool's result says so. The page's list and the card's list are compared with
`integrations/page_requests.py:same_json`, which keeps `true` and `false`
apart from 1 and 0. Only the card
that `tools/tool_implementations/sandbox/page_tools.py:_requests_card` makes
has that action, for
`HostPageTool.approval_details` and `PublishPageVersionTool.approval_details`,
and that card always shows the list. When a plugin hook also asks about such a call, the
user gets the same card with the hook's reason on it, and its approval
publishes the list. A hook's card for a call with no new list has the tool's
own action, `onyx:pages.host` or `onyx:pages.publish_version`, and shows no
list, so it never publishes one.
The approved call resolves its
list again and stores it only when the approved card is the publish card of
exactly this page, this version and this list
(`tools/tool_implementations/sandbox/page_tools.py:_approved_requests`). Each
tool refuses a call with unknown arguments. The store
(`integrations/page_requests.py:publish_page_requests__no_commit`) locks the
page's row and the artifact's row, refuses a list whose version is no
longer the newest one, and records the publisher's approval of the list, so
the card is the publisher's own answer. Who may publish a list is
`backend/onyx/db/hosted_page.py:user_can_edit_hosted_page` (the owner, and a
user with an `EDITOR` share). For a file that
the same call hosts, it is the file's owner, because the file has no role
yet. A new file version
copies the list of the version that the page showed before it, in the
publish's transaction
(`db/hosted_page_request.py:copy_page_requests__no_commit`, from
`db/chat.py:save_chat_artifact`), so a new version of the file changes no
request. A stop of the hosting deletes the page's requests of every version
(`backend/onyx/db/hosted_page.py:stop_hosting_chat_artifact__no_commit`), and a page that
is hosted again has none until a new card is approved. The rows cascade from
the version, and a deleted action leaves its row with no action, which is a
stopped request. The `artifact` built-in skill tells the agent how to
declare a list.

Two more things control a list. The setting
`hosted_page_data_requests_enabled` (default on, on the admin page
`/admin/artifacts`) is the first check of the rule
(`server/settings/store.py:load_page_data_requests_enabled`, off when the
settings cannot be read): off, no request can be listed and each request is
stopped with `turned_off`, also one with a kept result. Pages and saved data
do not read it, and an empty list still removes a page's requests. A page whose owner is not active stays open
for its shares, and its requests run on their logins. The chat of an
automation's run never changes a list: `_requests_card` gives no card there and
`_approved_requests` refuses a call that names `data_requests`, also with an approval from before
the run, and that call hosts nothing (`db/scheduled_task.py:get_run_of_chat_session`,
`RUN_REQUESTS_ERROR`). This is also so in a later turn that the owner sends
in that chat. A run's `publish_page` copies the list as every new version does.

**Hand-over of a page.** An admin hands a page of the admin's list to
another user with `PUT /chat/admin/pages/{artifact_id}/owner`
(`server/query_and_chat/chat_backend.py:hand_over_hosted_page_as_admin`,
audit action `hosted_page.hand_over`). The new owner must exist, be active
and have basic access. The route also answers while published artifacts are off, as
the admin's delete does. `backend/onyx/db/hosted_page.py:hand_over_hosted_page__no_commit`
locks the artifact's row and then the page's
(`lock_page_and_owner__no_commit`), the order of a delete of the page and of a
publish of data requests. It refuses the user who owns
the page. It makes a new chat of the new owner with the page's name and no
message, and `db/chat.py:move_chat_artifact__no_commit` gives the artifact
to that chat and that user. The artifact keeps its id, so the link, the
versions, the shares, the saved data and the request rows stay. A published
file belongs to its artifact's chat (`db/access.py:get_chat_output_file_owner`),
so the files follow. The move also takes the files out of every chat
message's file list, which gives access to a file too, so the old owner and
a reader of the old chat lose them. `chat_message.files` has no index, so
`db/chat.py:find_chat_artifact_file_messages` finds those messages in one
statement for all files, before the locks. Under the lock the move scans
again only for a file of a version that was published in between. The old chat's file list
(`get_chat_published_files`) and the old owner's library read the artifact's
chat and user, so they lose the page with no other change. The artifact
becomes PENDING for the search index, and the route deletes its document,
which names the old owner, and sends the indexing task. The hand-over removes
a share of the new owner, ends a warning that the page will be deleted, and
notifies the new owner (`NotificationType.HOSTED_PAGE_HANDED_OVER`). The old
owner's automations of the page pause through the sweep of gone pages
([[craft-scheduled-tasks]]). The request rows and each user's approval stay: a hand-over changes no
login that a request runs on. The audit event names the old owner that the hand-over read under
the lock.
The admin's list (`AdminHostedPage`) also has the integrations that a page
reads (`db/hosted_page_request.py:get_page_integration_names`) and the time
of its newest version.

A user who can open a page reads
`GET /chat/pages/{artifact_id}/requests`
(`integrations/page_requests.py:review_page_requests`): each request of the
newest version with its integration, its action, its arguments and the cause
that stops it on this user's login, the user's digest, and whether the
user approved it. Of a request on an integration that the user has no access
to, and of one whose action is gone, the user gets only the name, as the
member routes of [[mcp-and-custom-tools]] hide such an integration.
`POST /chat/pages/{artifact_id}/requests/approve`
(`approve_reviewed_requests__no_commit`) records the user's approval with
the digest that the user reviewed, and answers CONFLICT when the user's
digest differs now. Both routes resolve the page with `_page_for_reader`.

A page runs a request with
`POST /chat/pages/{artifact_id}/requests/{name}/run`
(`server/query_and_chat/chat_backend.py:run_hosted_page_request`) and the
version that it shows. The route resolves the page for the caller once with
`_page_for_reader`, as the other routes of a reader do: the owner, every
user that the page is shared with and a full admin run its requests, and any
other user gets the 404 of no page. `integrations/page_requests.py:run_page_request`
takes the caller: the rule, the approval, the credentials and the call are
that user's. Only a request of the newest version runs. The rule and the
approval check run before
a kept result is returned, before the call, and again after the call: a
request that stopped during its call gives no result, and Onyx does not keep
that result. The API server makes
the call, with no sandbox: `integrations/action_call.py` builds the chat tool
of the action and runs it, as the admin connection test does, in the thread
of the run. The call has two limits (`tools/models.py:ToolCallLimits`): it
ends at `PAGE_REQUEST_CALL_TIMEOUT_S`, and an HTTP response is read as a
stream and only up to `PAGE_REQUEST_RESULT_MAX_BYTES`
(`tools/tool_implementations/http_request.py:send_tool_request`). A chat call
has no such limits. The result is the action's own output: the response body
of an API, or `tools/tool_implementations/mcp/results.py:own_output` of an
MCP tool. Onyx keeps every outcome of a call in the cache backend, under a
key of the page, the user and a digest of the request's action, arguments and definition digest
and of the user's own sign-in (`kept_result_key`: the connection and
`user_integration_preference.enabled_at`, which each sign-in sets and a token
refresh does not), so no user gets what another user's login read, and
a request that a publish changed, or a sign-in with another account, never gets an old outcome. It keeps a
result, and the answer that a result is over the size limit, for 15 minutes
(`PAGE_REQUEST_KEPT_S`). It keeps a failed call and a call past the time
limit for one minute (`PAGE_REQUEST_FAILURE_KEPT_S`), so a request that fails
calls the app one time a minute for each user. A stopped
request is not an outcome of a call and is not kept. Runs of one user's request with
nothing kept make one call between them: the run that sets the claim key
makes the call, and the claim is a cache key with an expiry, not a lock, so
no run holds a database connection for the length of a call on the
PostgreSQL cache. A run that finds the claim of another run reads the cache
again for at most `PAGE_REQUEST_WAIT_S`, runs the rule again before it
returns what the other run kept, and else answers `in_progress`. The page's
host asks again after `in_progress`. The JSON body of each error has a
`reason` (`PageRequestErrorReason`: `unknown_request`, `stale_version`,
`stopped` with a `cause`, `failed`, `too_large`, `in_progress`).

**The web app.** While the admin setting `hosted_pages_enabled` is on, the open chat's panel
(not the shared view's, and not in incognito) shows
`sections/hosted-pages/OpenAsPageButton.tsx` in the URL bar of the tab of an
HTML file that belongs to the chat (`belongsToChat`). It hosts the artifact
(`lib/hostedPages/svc.ts:setChatArtifactHosted`) and opens `/artifacts/{artifact_id}` in a tab that it opened
before the request. That route is outside `/app`, so the page has the whole
window: `lib/sidebar/utils.ts:hasSidebar` gives it no rail or sidebar in
`layouts/chromes/AppShell.tsx`, and no `AppChrome` gives it a header
(`app/artifacts/layout.tsx` checks the sign-in).
`sections/hosted-pages/HostedPage.tsx` reads the page when it mounts and
again when the window gets the focus (the SWR default, which
`HOSTED_PAGE_SWR_OPTIONS` keeps), so a role that the owner changed reaches
the bar. The read of an earlier version does not run again on focus,
because a version never changes. The frame's key is the version, so that read loads a new frame only
for a newer version, and the same version keeps its state. The view runs
the page in `WidgetCard` with `page`:
`web/lib/shared/src/widgets/page.ts:buildPageFrameDocument` puts the page's
document in a wrapper frame whose policy stops the page from navigating,
`toPageMessage` drops its size and prompt messages, and a theme change loads
the page again, because the wrapper passes no message down. In page mode the
card shows a loader until the document is ready, and a page that stopped gets
a Reload artifact button in its place, which starts a new document from the HTML
already loaded, with no new fetch. The bar above the frame sits outside the
frame, where the page cannot change it. Its first row shows the way home, the page's name
and a menu. The menu's header is the date of the served version, and its
items are, in order: Open chat (owner), Edit in a new chat (`EDITOR`), Pin
or Unpin, Edit details (owner), Duplicate, Copy link, Version history
(owner), Export, and Delete (owner) in a group of its own. Its second row shows Refresh, which reads the page again and remounts the
frame, the time that the served version was published (`updated_at`), Comments and, for the
owner, Share. It shows no version number. The view reads the reader's `role`
from the page: only `OWNER` gets Share, and Open chat, Edit details, Version history and Delete in the
menu. Delete asks first because it removes the shares and deletes the comments. The
page and its second row use `background-tint-00`, which the frame gets as
`--color-background`. Share reads Shared while the page's
`has_shares` is true, and a change in the dialog reads the page again. Any other reader gets the owner's
email and their own role in the second row, or "Owned by" with the owner's email and "Admin view" in an
admin read (`admin_read`), and no link to the chat, whatever `chat_id` the server
sends, because a share of a page is no share of its chat. The bar and the
menu name no publisher: the owner's version history names the publisher of
each version. An `EDITOR` gets Edit in a new chat in the menu: a link to a new chat whose
composer holds a message with the page's id (`?user-prompt=`), which
the user completes and sends. The message has no name or title of the page,
because another user chose that text and the message goes out as the
editor's own. The agent's page tools make the edit there. The publish card of that chat
(`lib/timeline/chat/renderers/sandbox/PublishFilesToolRenderer.tsx`) shows the
page's version and a link that opens the page in a new tab, from the end
packet's `page`, also when the packet has no file, as for an editor.
`sections/hosted-pages/PageComments.tsx` is the comments panel. Comments in
the bar opens it beside the frame, in the same row, so the frame stays
mounted and the page keeps its state. It lists one server page of comments,
newest first: the open ones, and the resolved ones too after the reader
turns on its toggle, which shows only while `resolved_items` is above zero
and sends `include_resolved`
(`web/src/lib/swr-keys.ts:SWR_KEYS.hostedPageCommentsPage`). The heading
counts the open comments in both states. The panel shows each text as plain text without bidi controls, cut
to a few lines until the reader asks for more. A read that fails shows the
error and no comments of an earlier page. A
reader whose role is above `VIEWER` gets the
input and Resolve or Reopen. Delete shows where the server's `can_delete`
allows it, and asks first. An add goes back to the first page of the list.
A write that the server refuses with 403 reads the page again, so a reader
whose role went down loses the input.
On a phone the open panel lies over the frame, which keeps its size, until
the reader closes it.
`sections/hosted-pages/SharePageModal.tsx` is the owner's share dialog. It is
mounted outside the page's own SWR cache, so it reads the app's users and
groups. It is a compact dialog with no footer: the page's name, Copy link and
close in one row, a search field that adds people, and the list of shares
with an avatar and the role in
each row. The owner's row is text. The field offers groups only where
`hooks/useShareableGroups.ts` gives some, which is never below Enterprise,
and never offers the owner or a user or group that has a share.
Each change applies at once: a pick adds a viewer share, and the menu of a row
(`lib/permissions/components/SharePermissionMenu.tsx`) sets its role (Viewer,
Commenter or Editor) or removes it. The row shows the change and is off while
its request runs. Then the dialog reads the shares again, also after a
refusal, so a failed change goes back, and the error names its user or group.
The dialog shows no warning. A change
that the server took runs `onSaved`.
`/artifacts` itself (`sections/hosted-pages/SharedPages.tsx`) lists the pages of
other users that are shared with the user, one server page at a time. The
account menu links to it (`lib/app/components/AccountPopover.tsx`) while
`hosted_pages_enabled` is on and the user is signed in. With the setting off
the list asks the server for nothing.
Under the same conditions, a tab of the open chat's panel that shows the
newest version of an HTML file of the chat reads whether the artifact is
hosted (`lib/hostedPages/hooks.ts:useIsHostedPage`, outside the preview's own
SWR cache, so a write of that state reaches it). When it is,
`sections/file-preview/FilePreview.tsx:FilePreviewBody` runs the HTML in
`WidgetCard` with `page` in place of the static frame. An older version stays
static. The page's own view and this tab report an open to the server when
they start to run the page (`lib/hostedPages/hooks.ts:useRecordHostedPageOpen`),
which keeps the page from the delete of unused pages. `useSetChatArtifactHosted` writes the state after it hosts or stops a
page, and a refused read (the setting off, a deleted chat) reads as not
hosted.
A published artifact reads and writes its saved data
through messages, as it does everything. The frame's bridge
(`lib/widgets/bridge.ts`) gives a page, and not a visual, `window.onyx.data`
with `list`, `get`, `set` and `delete`. Each call posts a request with an
`id` (`listData`, `getData`, `setData`, `deleteData`), which
`web/lib/shared/src/widgets/messages.ts:parseWidgetPayload` checks: the name
against `PAGE_DATA_NAME`, which keeps a name from being a path segment such
as `..`, and a value as JSON text of at most `PAGE_DATA_VALUE_MAX_CHARACTERS`.
`sections/chat/WidgetCard.tsx` passes a page's request to the handler of
`PageDataContext`, which both views of a page give it
(`lib/hostedPages/hooks.ts:usePageData`,
`lib/hostedPages/data.ts:answerPageData`), and posts the answer with the same
`id` to the page's own frame, the one frame of the wrapper, because the
wrapper passes nothing down. The page's code runs in the bridge's own
window, where it can dispatch an event with any source and replace an
event's getters. So the bridge takes an answer only from an event that the
browser made (`isTrusted`), and reads its source and data through the
getters that it took before any page code ran. A visual's request, and a
page's with no handler, get no answer. A write needs a user action on both
sides. The bridge uses the flag that allows a prompt: a trusted press sets
it, and a write takes it within five seconds of the press
(`DATA_ACTION_MS`), the time that a browser keeps a user activation, so a
page can read a value and write it on one press. A native prompt keeps its
one second. Only a `conflict` gives it back, counted from the answer, so one
action allows one write that lands and a page can write again from the current value. `WidgetCard` refuses a write
unless the frame has the focus and the page's user activation is active, the
gate of a prompt and a link. It cannot count actions, and it does not take
the focus from the frame as a prompt does. It runs a page's requests one at a
time in the page's order and refuses those past `PAGE_DATA_MAX_QUEUED`, so a
page loads the server no faster than its answers come. `answerPageData` never
rejects. It names each refusal for the page's code (`conflict`, `read_only`,
`too_large`, `invalid`, `unavailable`), and after a `CONFLICT` it reads the
value again and gives it as `current`. The built-in skill
`backend/onyx/skills/builtin/artifact/SKILL.md` teaches the calls, and
tests run its example on the bridge and check that it names exactly the
functions of `onyx.data` (`lib/widgets/hostedPageSkillExample.test.ts`,
`lib/widgets/guidance.test.ts`). A test cannot dispatch a trusted event, so
`web/tests/setup/pageBridgeTestUtils.ts` calls the bridge's own listeners,
which it takes as the bridge adds them. The bridge has no path for tests.
A published artifact calls one of its data requests
with `window.onyx.request(name)`. The bridge posts `runRequest` with the
name and an `id` of the same count as the saved data requests, and nothing
else: the page cannot name an action, an argument or a version.
`parseWidgetPayload` checks the name against `PAGE_REQUEST_NAME`, the
server's pattern. `WidgetCard` puts the call in the same queue as the saved
data requests, with no user action, because it is a read, and the bridge
takes its answer by the same `data` message and the same trusted-event
checks. `lib/hostedPages/requests.ts:answerPageRequest` runs
`POST /chat/pages/{artifact_id}/requests/{name}/run` with the version that
the view shows: `HostedPageView.version` in the page's own view, and the
file's version in the chat's file tab. It asks again after the reason
`in_progress`, at most `PAGE_REQUEST_MAX_TRIES` times, and then answers
`busy`. A full queue answers `too_many`. `WidgetCard` gives each call an
`AbortSignal` that ends with the mounted frame: a queued call of a frame
that is gone does not run, the run in flight stops, and no answer goes to a
later document, which counts its ids from 1 again. It gives the page's code one code for each reason
(`PAGE_REQUEST_REASON_CODES`), the `cause` of a stopped request
(`PAGE_REQUEST_STOP_CAUSES`), and `unavailable` for a refusal with no
reason. A test reads the server's two enums and fails when one has a value
that this file lacks. The error's `message` is a sentence for the person in
the app's language (`chat.hostedPage.dataRequest.error`, picked in
`lib/hostedPages/hooks.ts:usePageData`), never the server's text. The page shows it: Onyx draws no notice of its own for
a failed request. `turned_off` is one of the causes: an
admin's setting, shown as the Data Requests switch of the admin page
(`views/admin/HostedPagesPage.tsx`) while published artifacts are on.
Before the first `runRequest` of a frame goes to the server,
`lib/hostedPages/requests.ts:askBeforeFirstRequest` reads the review, and
the frame's calls wait in their queue. It asks nothing when no answer of the
user can make a request run (`hasAnAnswer`): the list is approved or the
rule passes none of its requests, and Connect can fix no app
(`canConnectAnApp`, from the user's own list of integrations). Else
`sections/hosted-pages/HostedPage.tsx` and the chat's file tab
(`sections/chat/PublishedFileViews.tsx`) show
`sections/hosted-pages/PageRequestsAccessModal.tsx`: one row for each app
with its state and its requests (`sections/hosted-pages/PageRequestList.tsx`, which the
approval card also uses), unfolded while the list is not approved, one row
for the requests that the user gets only by name,
`sections/plugins/IntegrationConnectButton.tsx`
for an app that the user can connect, Allow while the list is not approved,
and Skip. The page picks when the question shows, so Allow takes a press
only `ALLOW_ARMS_AFTER_MS` after it. The question ends when the user approved the list and Connect can
fix no more of it, on Skip, and when the frame goes. The calls then go to
the server, which stops each one that the user did not allow or cannot run.
The question is one for each frame, so a page that loads again asks again.
The approval is Onyx's
own: the frame has no message for it. The dialog is outside the page's own
SWR cache, so a connect updates the app's list of integrations. The admin's list
(`views/admin/HostedPagesPage.tsx`) has a hand-over button in each row,
which asks for the new owner and says what a hand-over does, and shows the
integrations that a page reads and its last publish. After `stale_version`, the page's own view reads the page
again, and `sections/hosted-pages/HostedPage.tsx` keys the frame on the
version, so the newest version loads in a new frame. `usePageData` asks for that
read one time, however many queued calls report the old version. The chat's file tab
does not load again: it shows the version that the chat has.
The approval card of a publish of data requests
(`lib/timeline/chat/message/messageComponents/ToolApprovalCard.tsx`) is
`sections/hosted-pages/PageRequestsApprovalCard.tsx` when the request is of
`host_page` or `publish_page_version` and its arguments are the server's `PageRequestsApproval`
(`lib/hostedPages/approval.ts:isPageRequestsApproval`). It shows the page's
name and each request with its app, action and arguments on the shared
`ApprovalCard`, with Publish and Reject and no approval for the chat. Any
other payload shows as the generic card. The card is the chat's, so a
page's code cannot draw or answer it.

---

## Contracts and traps

1. `page-reader-check` **Every route that a reader of a published artifact calls
   resolves the page with `_page_for_reader`.**
   (`server/query_and_chat/chat_backend.py:_page_for_reader`) It reads the
   role on each call, so a removed share ends the access at once. A route
   that uses `_own_artifact_for_page` shuts out the users that the page is
   shared with. A route that uses neither serves the page to every user who
   is signed in. A route that changes the hosting or the shares stays with
   the owner (`_own_artifact_for_page`, `_own_hosted_page`). A route that
   writes or resolves a comment uses `_require_page_commenter`, which shuts out
   a viewer. A route that reads or restores an earlier version uses
   `_require_page_owner_for_versions`, and `get_hosted_page` uses it when
   the call names `version`: a share opens the artifact as it is at the time
   of the read, and an earlier version can hold what the owner removed before
   the share. A user with no
   share gets the same 404 as for no page, so a link cannot probe. A full
   admin is the one user who reads a page with no share, as a viewer.
2. `page-comments-outside-frame` **The comments of a published artifact never reach
   the page's frame.** The comment routes serve the Onyx page, which shows
   the comments beside the frame. The page's code is not trusted. It runs
   in a frame with no session, and the messages that a page sends have none
   for comments (`web/lib/shared/src/widgets/page.ts:toPageMessage`). A
   frame message that reads or writes comments would let a page read them,
   or write as the user who has the page open.
3. `page-switches-fail-closed` **Read the two switches only through their
   loaders, or from `load_settings(raise_on_error=True)`.** `Settings()`
   defaults both to on, and `server/settings/store.py:load_settings` falls
   back to `Settings()` when the store cannot be read. So code that reads the
   field from a plain `load_settings()` turns pages on after a read error,
   also for an admin who turned them off. `load_hosted_pages_enabled` and
   `load_page_data_requests_enabled` answer off then. Each path reads the
   switch on its own call: the routes
   (`backend/onyx/db/hosted_page.py:require_hosted_pages`), the role
   (`get_hosted_page_role` gives none while off), each page tool and the
   automation paths ([[craft-scheduled-tasks]]). The retention task
   (`check_for_unused_hosted_pages`), on beat and on the poller, also needs
   the retention period, so it reads `hosted_pages_enabled` from
   `load_settings(raise_on_error=True)` and does nothing when that raises. The
   admin's list, delete, share removal and hand-over answer while pages are
   off, on purpose.
4. `page-default-reaches-unset-records-only` **A default of a setting reaches
   only a record that has no value for it.**
   `server/settings/store.py:store_settings` writes every field of the model,
   so the first save of any setting stores the switches as they are then. A
   later change of a default in `Settings` does not change such a record, and
   a stored false cannot be told from an admin's choice.
5. `page-edit-one-function` **Who can change a page is
   `backend/onyx/db/hosted_page.py:user_can_edit_hosted_page`.** The publish
   tools, the saved data writes (`server/query_and_chat/chat_backend.py:_page_for_writer`)
   and the automation checks ask it. Sharing, the stop of the hosting, a
   restore and a delete stay with the owner: those paths read the owner's
   chat and not the role. A new write path that checks only that the user
   can open the page lets a viewer write.
6. `page-write-needs-user-action` **A page writes its saved data only after
   the person who uses it acts in it.** The bridge takes a write within
   `DATA_ACTION_MS` of a trusted press (`web/src/lib/widgets/bridge.ts`), and
   `web/src/sections/chat/WidgetCard.tsx` refuses a write unless the frame
   has the focus and an active user activation. A page's code is not
   trusted, and it runs with the rights of each reader who can edit. A write
   path that skips one of the two checks lets a page write in the background
   as that reader.
7. `page-request-one-rule` **`integrations/page_requests.py:page_request_problem`
   is the one rule for a data request.** A publish asks it for the publisher
   with no digest. A run asks it for the caller with the stored digest
   before it returns a kept result, before the call and after the call. A
   path that lists or runs a request, or returns a kept result, without the
   rule serves data after an admin, the user or the app stopped it.
8. `page-requests-run-on-the-caller` **A data request runs only on the login
   of the user who asked for it, and only after that user approved the
   page's list as that user is shown it, from that publisher.**
   `integrations/page_requests.py:run_page_request` takes the
   caller, checks the approval (`approval_hash`) beside the rule, and keeps each
   outcome under that user (`kept_result_key`). Code that runs a request
   for a user on another login, that returns one user's kept outcome to
   another user, or that skips the approval reads a person's data for a
   page that the person did not allow. The chat of an automation's run
   never changes a list.
9. `page-delete-locks-artifact-first` **A delete, a hand-over and a publish of
   data requests lock the artifact's row and then the page's
   row.** (`backend/onyx/db/hosted_page.py:lock_page_and_owner__no_commit`)
   Another order can deadlock with one of them. An approval locks only the
   page's row.
10. `page-retention-needs-the-warning` **The retention task deletes only a
    page whose owner has had the warning for its whole week.**
    (`background/celery/tasks/hosted_pages/tasks.py:check_for_unused_hosted_pages`,
    `backend/onyx/db/hosted_page.py:lock_hosted_page_due_for_delete`) A
    shorter period, a restart of the workers and a time with pages off give
    each page a new week. A refresh by an automation, a read of the page's
    HTML and a comment are no open.
11. `shared-page-search-and-read-only` **Only the search and the read of
    the library tools reach a page of another user, and only its newest
    version.** `tools/tool_implementations/sandbox/artifact_operations.py:_published_file`
    takes `shared_page_ids` from `search_artifacts` and `_published_texts`
    only, so a copy, a replace, a rename, a restore and a delete find no
    shared page. `db/chat.py:get_user_published_file` gives no earlier
    version of a shared page, which can hold what the owner removed before
    the share. Each call reads the shares from the database
    (`backend/onyx/db/hosted_page.py:get_shared_page_ids`), and the search
    reads them again before its results, because the search index can hold a
    page whose share ended. While the newest version of a shared page is
    not in the search index (`content_indexed` false), the index can hold
    the chunks of its previous version, so the search gives the page no
    snippets and keeps it only when a query matches its name or title. The
    page's search document keeps the owner as
    its only ACL entry ([[file-store-and-user-files]]), so the database
    lookup is the access check, and ordinary search never finds a shared
    page. A new library operation that passes `shared_page_ids` lets a
    viewer change a page or read an earlier version.

---

## Decisions

- **No server runs for a page.** The page is a versioned file that the
  reader's browser runs, so the owner's sandbox can be asleep. Data requests
  run in the API server for the same reason.
- **The frame has no identity.** Every request of a page goes through the
  Onyx page around the frame, which checks it. So the share check, the user
  action rule and the request list hold whatever the page's code does.
- **Each reader's own login reads the live data.** The publisher approves a
  fixed list of read actions for the page, the page can ask for one only by
  its name, and each reader allows that list before it runs on their login.
  The file and the saved data are the same for every reader.
- **A group share is never widened.** A downgrade to Community removes the
  group shares and makes no page public.

---

## Dependencies

- [[file-store-and-user-files]]: the artifact, its versions and their files,
  and the publish and delete that a page uses.
- [[chat-frontend]]: the output panel and the frame card and bridge that run
  a page.
- [[code-execution]]: the sandbox turn and VM that the page tools use.
- [[skills]]: the `artifact` built-in skill.
- [[mcp-and-custom-tools]]: the integrations, the action policy and the call
  of an action that a data request uses.
- [[craft-scheduled-tasks]]: the automation that refreshes a page.
- [[chat-preferences]]: the `Settings` store that holds the three settings.
- [[notifications]]: the warning of an unused page, the hand-over notice and
  the notice of changed data requests.
- [[editions-and-gating]]: the tier check and the Community refusal of a
  group share.
- [[billing]]: the Community downgrade that removes the group shares.
- [[observability]]: the audit events of the admin actions.
- [[background-jobs]]: the beat task that runs the retention, and the poller
  that runs it where no Celery runs.

---

## Verification

- `backend/tests/external_dependency_unit/db/` (the `test_hosted_page_*`
  modules and the `test_chat_artifact_listing` module) covers hosting, shares,
  editors, comments and saved data on a real database.
- `backend/tests/external_dependency_unit/integrations/` (the
  `test_hosted_page_*` modules) covers the data requests, their run, their
  controls and the hand-over.
- `backend/tests/external_dependency_unit/background/test_hosted_page_retention.py`
  covers the retention, and
  `backend/tests/external_dependency_unit/scheduled_tasks/test_page_refresh.py`
  the automation refresh.
- `backend/tests/unit/onyx/server/settings/test_switches_fail_closed.py`
  covers the defaults and the fail-closed loaders of the switches.
- `web/src/sections/hosted-pages/`, `web/src/lib/hostedPages/` and
  `web/src/lib/widgets/` hold the Jest tests of the view, the data calls and
  the bridge.
- By hand: open a page as a user with no share who is no admin and as a viewer, and check
  that the first gets the not-available state and the second cannot write.
