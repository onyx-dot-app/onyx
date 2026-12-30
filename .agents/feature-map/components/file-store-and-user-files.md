# File Store and User Files

> Files that users give Onyx directly (chat attachments, project files and agent files) and the files that tools generate. This component owns the blob store, the `UserFile` lifecycle from upload to deletion, text extraction and token counts, user-file indexing, and the route that serves a file back.

**Verified against:** `6bac4e012f` (2026-10-29)
**Edition:** CE. EE adds the group shares of hosted pages.

---

## User experience

- **A user** drops a file into the composer, a project or an agent. The upload
  returns at once. While the request sends, the file card shows the percent
  sent (`lib/projects/uploadProgress.ts`; the request uses `XMLHttpRequest`
  for progress). In the composer, removing an uploading file cancels it with
  no error toast. When no file of its batch is left, the request aborts if
  part of its body is unsent; once the whole body is sent, it finishes and
  the cancelled files are deleted with the delete endpoint. The
  file shows "processing" until indexing finishes. A file
  that is too large, has too many tokens, has a password, or has no
  extractable text is rejected with a reason. Spreadsheets over the token limit
  are accepted but not indexed.
- **An image** goes to the model as an image. Images inside a PDF, DOCX or
  PPTX are described by a vision model at indexing time, when an admin turns
  image analysis on. No step does OCR. A PDF image extraction failure is logged;
  extracted text remains available.
- **Generated files**, such as images from the image tool (and the files of
  the removed Python tool in older chats), show inline and can be downloaded
  by users who can read the chat session.
- **Deleting a file** that is still in a project or on an agent does not
  delete it. The response lists the projects and agents to remove it from
  first.
- **Incognito attachments** work like other uploads, but are never indexed for
  search and never join a project. A sweep deletes them after the session ends.
- **Admins** set the upload size limit and the token limit in workspace
  settings. They can set an Unstructured API key, which sends every file to
  that service for extraction ([[#unstructured-key-changes-extraction]]).
- **Operators** choose the storage backend (S3-compatible, GCS, Azure or
  Postgres) with `FILE_STORE_BACKEND`. `backend/onyx/file_store/README.md`
  lists the settings.

When a file cannot be read later, the user sees a 404 for a file they cannot
read and for a file that does not exist. The two cases look the same on
purpose ([[#read-check-404]]).

---

## Scope

This component owns the blob store and its backends, the file records, text
extraction and file-type rules, the `UserFile` rows and their processing,
sync and delete tasks, the user-file indexing adapter, `FileReaderTool`, the
upload, status and delete routes, and the `/chat/file/{file_id}` serving route
with its read check.

Neighbours own the rest:
- [[projects]]: project rows, and whether context files go inline or through
  retrieval on a turn. The upload routes sit in the projects API module but
  belong here.
- [[context-assembly]]: how inline file text sits in the prompt.
- [[agents-personas]]: which agents a file is attached to, and their audience.
- [[access-control]]: the document ACL that connector files use.
- [[indexing-pipeline]]: the pipeline that the user-file adapter plugs into.
- [[craft-sandboxes]]: the Craft user library, which also writes
  `FileOrigin.USER_FILE` blobs but has no `UserFile` rows.

---

## Architecture

```
POST /user/projects/file/upload             server/features/projects/api.py:upload_user_files
  upload_files_to_user_files_with_indexing  server/features/projects/upload.py
    create_user_files
      categorize_uploaded_files             extract text, count tokens, reject (in the request)
      upload_files(FileOrigin.USER_FILE)    blob + FileRecord
      UserFile rows                         PROCESSING or SKIPPED, project link
    enqueue PROCESS_SINGLE_USER_FILE        or BackgroundTasks when DISABLE_VECTOR_DB
process_user_file_impl                      user_file_processing/tasks.py
  consume_user_file_processing_attempt      db/user_file.py; FAILED past USER_FILE_PROCESSING_MAX_ATTEMPTS pickups
  _load_user_file_documents                 LocalFileConnector; document id = str(UserFile.id)
  incognito or DISABLE_VECTOR_DB -> _process_user_file_without_vector_db (plaintext, no chunks)
  else -> _process_user_file_with_indexing  run_indexing_pipeline + UserFileIndexingAdapter
  -> COMPLETED, or FAILED on error
link, unlink, share change -> needs_project_sync / needs_persona_sync
  project_sync_user_file_impl               rewrites project_ids, persona_ids and ACL on chunks
DELETE /user/projects/file/{id} -> DELETING -> delete_user_file_impl
  index delete -> preview + blob + plaintext delete -> row delete
```

**Two ids.** `FileRecord.file_id` names a blob. `UserFile.id` is a UUID that
the frontend, the model and the index use. `UserFile.file_id` holds the blob id
by value, with no foreign key, and several user files can hold one blob id.
`fetch_chat_file` accepts either id: it loads a user file by its id
(`db/user_file.py:get_user_file_by_id`) and serves its blob.

**One record for every backend.** `db/file_record.py:upsert_filerecord` writes
the `FileRecord` row for every backend. The Postgres backend adds a
`FileContent` row that points at a large object. Callers use `FileStore`
through `get_default_file_store` and never branch on the backend. The one
exception is presigned URLs: only the cloud backends have them, so a caller
checks `isinstance(store, PresignableFileStore)` first.

The S3, GCS and Azure stores upload the object first, then write and commit
the record through `file_store/file_store.py:record_uploaded_object`. When the
record write or commit fails, it deletes the upload unless a committed record
points at that object, then raises the original error. The S3 store also
deletes the copy in the legacy MinIO store ([[#minio-dual-store]]). The Postgres
store writes its large object in the record's transaction.

`upsert_filerecord` also stamps a blob saved during a `USAGE_ONLY` incognito
turn with its session id (`CURRENT_CONTENT_FREE_SESSION_ID_CONTEXTVAR`, set by
`chat/execution.py:start_chat_turn`). The incognito cleanup finds blobs only
through that stamp.

**Token counts are written twice.** `categorize_uploaded_files` counts tokens
at upload with the default chat model's tokenizer, and estimates images from
their pixel size. Processing then writes `UserFile.token_count` again: the
indexing adapter counts the extracted text, and the no-index path counts it
with the default LLM tokenizer. [[projects]] reads the count for its fit check.

**The indexing adapter.** `indexing/adapters/user_file_indexing_adapter.py`
holds the file's document write lock
([[indexing-pipeline#no-transaction-across-index-write]]) for the whole
batch. The delete task and the project sync take the same lock, so while it
holds, they run before or after an indexing write, not during it. The adapter also locks
`UserFile` rows with `NOWAIT` and retries (`_acquire_user_file_locks`), each
time in a new short session. Its `lock_context` yields an opener that takes
the row lock in a fresh transaction for each step: the pipeline takes it for
the enrichment reads, releases it for the index write, the token count and the
plaintext store (`after_index_write`), and takes it again for `post_index`.
The pipeline and the task hold no session during the LLM, embedding, index or
file-store calls. The row lock raises `UserFileDeletingSkip`, a
`ConnectorStopSignal`, for a file that is gone or being deleted. A status
change to `DELETING` does not wait for the write lock, so after the pipeline
the task re-reads the file and, if it is gone or `DELETING`, deletes its
chunks (and, on the primary pass, its plaintext) again. This re-read also
recovers most writes that landed after a lost lock. On a secondary-index write `post_index` changes no status and sends
no notification; the primary pass does them ([[indexing-pipeline]]).

**Generated files.** The image tool (through
`file_store/utils.py:save_files`) saves blobs with
`FileOrigin.CHAT_IMAGE_GEN` and the session stamp (as the removed Python tool did), through
`file_store/utils.py:save_chat_output_file`. The sandbox tool
`library_create_library_file` saves files from the user's VM with `FileOrigin.CHAT_ARTIFACT`
(`tools/tool_implementations/sandbox/sandbox_tools.py:LibraryCreateLibraryFileTool`)
through `db/chat.py:save_chat_artifact`. Each file is a version of an
artifact: `db/models.py:ChatArtifact` is one VM path in one root chat
session, with the chat's owner (`user_id`, set from the chat when the
artifact is created),
and `ChatArtifactVersion` numbers its files from 1 and holds each
file's title and `version_reason` (a replace's, update's or restore's note).
A delete (`library_manage_library`, after the user approves) removes
an artifact (`db/chat.py:delete_chat_artifact`). Cleanup has one owner per
level: `delete_chat_artifact_files` cleans up one version by its file id (its
thumbnail and preview PDF, then its file, whose delete removes the version
row, in the transaction that holds the version's row lock and finds no link
left, so a preview that a conversion links meanwhile goes too or never
links), and whatever belongs
to the whole artifact runs after the commit that removes the artifact row,
in every path that removes one. Other chats' cards of a deleted artifact
keep their saved name, and their download is not found. A restore or update
(`library_manage_library`) copies a version's file, thumbnail and preview PDF into new records
(`db/chat.py:append_copied_artifact_version`), since the file store has no
copy. An artifact's name
is `ChatArtifact.name` once a rename (`library_manage_library`) sets it, else the
`FileRecord.display_name` of the version that the read selects, by default the
newest available one; every read of the name
uses that one expression (`db/chat.py:_newest_available_version`), and a
later publish of the path keeps it. The download's Content-Disposition keeps
the record's name. The sandbox tools `library_list` and `library_prepare_materialize`
([[code-execution]]) read these rows for the owner's chats that are not
deleted; the default list order reads the index on `(user_id, updated_at
DESC)`, and the other sorts read all of the owner's artifacts. The save writes the file record, upserts the artifact (its row
lock serializes concurrent publishes of one path) and adds the next version in
one commit. A replace (`library_replace_library_file`, or the artifact
tool's publish with a url and file_path) adds the version to an existing
artifact by ID instead (`ArtifactById`), also from another chat of the owner:
the artifact keeps its chat, path, name and type (the file's extension must
match), and the version's file joins the replacing chat's message files. The
artifact tool's publish with a url and path is an update instead: it shows
the generic tool card and attaches no file to the message. A PDF, PowerPoint or Word file of at most 20 MiB also gets a
thumbnail: `HarnessSandbox.render_preview` draws a JPEG of its first page in
the VM, and the save writes it first as a `FileOrigin.CHAT_ARTIFACT_THUMBNAIL`
record that `ChatArtifactVersion.thumbnail_file_id` links (`ON DELETE SET
NULL`: a version stays valid without it). A PowerPoint or Word file also gets
the PDF of the same render, a `FileOrigin.CHAT_FILE_PREVIEW` record that
`ChatArtifactVersion.preview_file_id` links the same way
(`db/chat.py:save_chat_file_preview` owns its origin, type and name). A
render that fails, raises or runs out of the publish budget, and a
thumbnail or preview save that fails, leave the link null; they never fail
the publish. A PDF over `RENDER_PREVIEW_MAX_PDF_BYTES` leaves only the
preview out. They get a
`FileRecord` but no `UserFile`. The chat shows them
through `/chat/file/{file_id}`. `GET /chat/artifacts/{artifact_id}?version=N`
(`server/query_and_chat/chat_backend.py:get_chat_artifact`) gives a version,
by default the newest available, with its chat and how the user may open
it (`access`): `owner` of the chat, `chat_reader` of it
(`db/access.py:user_can_read_chat_session`, a public share), or, only for an
explicit version, `file_only` for anyone who can download that version
(`backend/onyx/access/access.py:user_can_access_chat_file`, such as a reader of another
chat whose replace added it). Otherwise, and for a deleted chat, 404; the
web opens an artifact link (`{WEB_DOMAIN}/app/artifacts/<artifact_id>/v<N>`)
with it. A chat delete deletes a published file and its
thumbnail through its artifact's versions, also when its response never saved; a saved response
also lists it in `ChatMessage.files` ([[chat-persistence]]). The version rows
cascade from the file record and the artifact, and the artifact from the chat
session, so a chat delete must delete the files before the session.

**Hosted pages.** The owner of a chat can host an HTML published file as a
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
the reader's role to the owner and to a user that the page is shared with,
with `Cache-Control: private, no-store`, and checks the size again. Only the
owner gets the chat's id, because the id alone opens a chat that is shared by
link.
`GET /chat/artifacts/{artifact_id}/page`
(`get_hosted_page_state`) tells the owner whether the artifact is hosted. All
four answer `FEATURE_DISABLED` while
the admin setting `hosted_pages_enabled` is off, which is the default
(`server/settings/store.py:load_hosted_pages_enabled` fails closed), and 404
for an artifact that the user cannot open. [[chat-frontend]] has the page's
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
`.../groups/{group_id}` set and remove one share. There, a user that the page
is shared with gets `INSUFFICIENT_PERMISSIONS`. The Enterprise function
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
sends no notification. [[chat-frontend]] has the share dialog and the list of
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
with a page ([[craft-scheduled-tasks]] "Hosted page") and the
`publish_page_version` tool
(`tools/tool_implementations/sandbox/page_tools.py:PublishPageVersionTool`),
which a chat with the `host_page` tool gets and which takes the page's ID.
The `copy_page` tool (`CopyPageTool`,
`tools/tool_implementations/sandbox/artifact_operations.py:copy_page`)
writes the newest version of a page that the user can edit into the VM, at
`pages/<page id>/<the page's file name>` of the working directory: the
tools over a user's published files reach only the user's own chats. A
second copy of a page replaces the first.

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

Only the owner reads and restores the earlier versions of a page
([[#page-reader-check]]). `GET /chat/pages/{artifact_id}/versions`
(`list_hosted_page_versions`) lists the versions that the page can serve,
newest first, each with its publisher's email, and
`GET /chat/pages/{artifact_id}?version=N` (`get_hosted_page`) gives one.
`POST /chat/pages/{artifact_id}/versions/{version}/restore`
(`restore_hosted_page_version`,
`backend/onyx/db/hosted_page.py:restore_page_version`) publishes the content
of an earlier version as the page's next version, through the save of a
publish (`db/chat.py:append_copied_artifact_version`), with the size limit
and the check of the version that the caller saw. A `VIEWER`, a
`COMMENTER` and an `EDITOR` get `INSUFFICIENT_PERMISSIONS` on the three.
Without `version`, `get_hosted_page` serves every role.

Three routes act for the reader, whatever the role. `PUT` and
`DELETE /chat/pages/{artifact_id}/pin` (`pin_hosted_page`,
`unpin_hosted_page`) add and remove the user's row in
`user__pinned_hosted_page`, which cascades from the user and from the
`hosted_page` row. The row stays when the user loses access: the unpin
reads no role, and `GET /chat/pinned-pages` (`list_pinned_pages`) lists
only the pins that the user can open at that time, earliest pin first.
`POST /chat/pages/{artifact_id}/duplicate` (`duplicate_hosted_page`,
`backend/onyx/db/hosted_page.py:duplicate_page_for_user`) hosts the newest
version as version 1 of a new page in a new chat of the caller, with no
shares, comments, pins or saved data. Its data requests wait for the caller,
except those that the caller approved as the owner of the source.
`PUT /chat/pages/{artifact_id}/details` (`edit_hosted_page_details`) gives
the newest version a title, for the owner only.

`select_editable_hosted_pages` is `select_hosted_pages` for the pages that a
user can edit, and it does not read the setting.
`select_pages_kept_by_automations` is the same with each group share as its
row has it, whatever the tier: the automation checks use it for a page that
is gone, so a tier that reads wrong for a time pauses no automation. `GET /chat/pages?page_num=0&page_size=25`
(`list_editable_hosted_pages`, `list_pages_editable_by_user`) lists the
hosted pages that the user can edit, each with its owner's email and the
user's role, paged as the shared list is, for the page picker of the
automation form.

A comment is plain text on the page as a whole (table `hosted_page_comment`,
routes under `/chat/pages/{artifact_id}/comments`). Its row cascades from the
`hosted_page` row and names no version, so a new version keeps the comments,
and a stop of the hosting and each delete of the page remove them. Every user who
can open the page reads the comments, newest first
(`server/query_and_chat/chat_backend.py:list_hosted_page_comments`). A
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
an open. An open by a user that the page is shared with counts as one, and
the warning goes to the owner only. The task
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
hosted pages are off, the task ends every warning and deletes nothing. It
does nothing while the settings cannot be read. A page of a deleted chat
gets no warning, so this task does not delete it. The period is the setting
`hosted_page_retention_days` (90 by default), which an admin selects in the
Hosted Pages card of Chat Preferences while hosted pages are on
(`web/src/views/admin/ChatPreferencesPage.tsx`). The same task deletes the
versions of a hosted page past its newest 20
(`backend/onyx/db/hosted_page.py:HOSTED_PAGE_KEPT_VERSIONS`, `get_old_page_version_files`),
with `db/chat.py:delete_chat_artifact_files`. A file that is not hosted keeps
every version. The step lists the versions once a run and takes no lock, so
a file whose hosting stops during a run can still lose the versions that the
run listed. A deployment without
background workers runs no retention.

An admin sees the hosted pages of every user and can delete one: the
sub-page `/admin/chat-preferences/hosted-pages` of Chat Preferences
(`web/src/views/admin/HostedPagesPage.tsx`), which the Hosted Pages card
links to also while the setting is off, reads `GET /chat/admin/pages` in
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
These routes need full admin access and answer while hosted pages are off.
An admin opens a page of another user only through a share.

A hosted page has saved data: a store of named JSON values in
`hosted_page_data`, keyed on the `hosted_page` row and not on a version, so a
new version keeps it and every delete of the page or stop of its hosting
removes it through the foreign key. `GET /chat/pages/{artifact_id}/data`
lists the names with each value's revision and size, without the values,
and `GET`, `PUT` and `DELETE /chat/pages/{artifact_id}/data/{name}` read,
write and delete one value (`server/query_and_chat/chat_backend.py:list_hosted_page_data`,
`get_hosted_page_data`, `write_hosted_page_data`, `delete_hosted_page_data`).
Each route resolves the page through one helper. The reads use
`_page_for_reader`, the share check of every reader route, so the owner and
a user with a share read, and a user with no role gets `NOT_FOUND`. The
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
(`tools/tool_implementations/sandbox/page_data_tools.py`), for a hosted page
that the turn's user can edit. They call the same functions, so the agent's
write follows the revision rule, and an automation writes as its owner.
The chat of an automation run with a page has them beside `publish_page`,
for that page only, and a write there makes the run a success
([[craft-scheduled-tasks]]). A code mode program can pass at most 256 KiB of arguments to a write, and the write tool refuses a larger value from any call (`TOO_LARGE_ERROR`). The
open page reaches the routes only through the Onyx page around its frame
([[chat-frontend]]). A stop of the hosting deletes the saved data with the
`hosted_page` row. The confirmation of the stop and the customer docs warn
of it.

**Page data requests.** A hosted page can have data requests: read actions
of integrations with fixed arguments. The page asks for one by its name, and
it runs on the login of the page's owner (`chat_artifact.user_id`), whoever
opens the page and whoever published the list. `hosted_page_request` holds
the list of each version (`db/hosted_page_request.py`): the action, the
arguments, and the pins of the publish. The pins are a digest of what a call
of the action sends, and for the owner's own sign-in the connection id and
`user_integration_preference.enabled_at`, which each sign-in sets and a token
refresh does not. A workspace-wide connection has no pin.
`integrations/page_requests.py:page_request_problem` is the one rule: the
owner is active, the action is available and marked as a read, the owner has
access to the integration and has it on, the policy function gives Allow with
nobody to ask (`integrations/policy.py:resolve_action_policies`), and the
owner's sign-in resolves. The owner's saved Always allow does not count, as
for a scheduled task, so an admin's Ask stops a request. The owner's own Ask
or Blocked stops it too. A publish
asks it with no pins. A run asks it with the stored pins, so a request also
stops when its action or the owner's own sign-in is not what the publish saw.
A stop from a rule or from lost access ends when its cause ends. A pin that
differs needs a new publish. `PageRequestStopCause` names each cause.
The agent publishes a list with the `data_requests` argument of `host_page`,
or of `publish_page_version`
(`tools/tool_implementations/sandbox/page_tools.py:PublishPageVersionTool`)
for a new version of a page that the user can edit.
The argument is the whole list: an empty list removes every request, and no
argument keeps the list. A list that the page does not have, or that has a
stopped request,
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
page's row and the artifact's row, and refuses a list whose version is no
longer the newest one. Who may publish a list is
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
stopped request. The `hosted-page` built-in skill tells the agent how to
declare a list.

Three more things control a list. The setting
`hosted_page_data_requests_enabled` (default on, in the Hosted Pages card of
Chat Preferences) is the first check of the rule
(`server/settings/store.py:load_page_data_requests_enabled`, off when the
settings cannot be read): off, no request can be listed and each request is
stopped with `turned_off`, also one with a kept result. Pages and saved data
do not read it, and an empty list still removes a page's requests. Each
request pins the page's owner at its publish (`hosted_page_request.owner_id`,
in `PageRequestPins`). A request whose page has another owner now is stopped
with `owner_changed`, and so is a row with no pinned owner: the list waits
until the page's owner turns it on or publishes it. While a list waits, the
publish of a user who is not the owner stores its rows with no pinned owner,
and cannot remove the list (`publish_page_requests__no_commit`, which takes
the approver). Else a publish pins the page's owner, whoever approves. The
migration gives each row from before it the owner of its page. The pin is in
the key of the kept result, and a new file version copies it. A page whose owner is not active stays open
for its shares, with each request stopped (`owner_inactive`). The chat of an
automation's run never changes a list: `_requests_card` gives no card there and
`_approved_requests` refuses a call that names `data_requests`, also with an approval from before
the run, and that call hosts nothing (`db/scheduled_task.py:get_run_of_chat_session`,
`RUN_REQUESTS_ERROR`). This is also so in a later turn that the owner sends
in that chat. A run's `publish_page` copies the list as every new version does.

**Hand-over of a page.** An admin hands a page of the admin's list to
another user with `PUT /chat/admin/pages/{artifact_id}/owner`
(`server/query_and_chat/chat_backend.py:hand_over_hosted_page_as_admin`,
audit action `hosted_page.hand_over`). The new owner must exist, be active
and have basic access. The route also answers while hosted pages are off, as
the admin's delete does. `backend/onyx/db/hosted_page.py:hand_over_hosted_page__no_commit`
locks the artifact's row and then the page's
(`lock_page_and_owner__no_commit`), the order of a delete of the page, of a
publish of data requests and of a turn-on. It refuses the user who owns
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
([[craft-scheduled-tasks]]). The hand-over takes the pinned owner off the
page's request rows (`unpin_page_requests_owner__no_commit`), so every data
request is off (`owner_changed`), also after a hand-over back to an earlier
owner. The audit event names the old owner that the hand-over read under
the lock. The new owner reads
`GET /chat/pages/{artifact_id}/requests`
(`integrations/page_requests.py:review_page_requests`): the shares with
their roles, and each request of the newest version with the cause that
stops it on this owner's login. `POST /chat/pages/{artifact_id}/requests/turn-on`
(`turn_on_page_requests__no_commit`) pins the list to the owner, only for a
list that waits for its owner, and only when the rule lists every
request on this owner's login now. The call names the version that the
owner reviewed and is refused when the page has a newer one. A list that an
editor publishes (`publish_page_requests__no_commit`) is pinned to the
page's owner and runs at once, except while the page's list waits for its
owner after a hand-over: it then waits too, and an editor cannot empty it. Both routes are for the page's owner
only. `HostedPageView.requests_wait_for_owner` tells the owner's page view.
The admin's list (`AdminHostedPage`) also has the integrations that a page
reads (`db/hosted_page_request.py:get_page_integration_names`) and the time
of its newest version.

A page runs a request with
`POST /chat/pages/{artifact_id}/requests/{name}/run`
(`server/query_and_chat/chat_backend.py:run_hosted_page_request`) and the
version that it shows. The route resolves the page for the caller once with
`_page_for_reader`, as the other routes of a reader do: the owner and every
user that the page is shared with run its requests, and a user with no role
gets the 404 of no page. `integrations/page_requests.py:run_page_request`
takes no user: each call is the owner's, so a viewer gets the data that the
owner's login reads. Only a request of the newest version runs. The rule runs before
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
key of the page and a digest of the request's action, arguments and pins, so
a request that a publish changed never gets an old outcome. It keeps a
result, and the answer that a result is over the size limit, for 15 minutes
(`PAGE_REQUEST_KEPT_S`). It keeps a failed call and a call past the time
limit for one minute (`PAGE_REQUEST_FAILURE_KEPT_S`), so a request that fails
calls the app one time a minute, whatever the number of viewers. A stopped
request is not an outcome of a call and is not kept. Runs of a request with
nothing kept make one call between them: the run that sets the claim key
makes the call, and the claim is a cache key with an expiry, not a lock, so
no run holds a database connection for the length of a call on the
PostgreSQL cache. A run that finds the claim of another run reads the cache
again for at most `PAGE_REQUEST_WAIT_S`, runs the rule again before it
returns what the other run kept, and else answers `in_progress`. The page's
host asks again after `in_progress`. The JSON body of each error has a
`reason` (`PageRequestErrorReason`: `unknown_request`, `stale_version`,
`stopped` with a `cause`, `failed`, `too_large`, `in_progress`).

**Published file text and search.** Each artifact is one search document,
`str(chat_artifact.id)`, with source `DocumentSource.CHAT_ARTIFACT`, the
owner's current email as its only ACL entry, no projects, personas or document
sets, and the link `tools/tool_implementations/sandbox/models.py:artifact_url` of its newest available
version ([[internal-search]]). `ChatArtifact.index_status` (`PENDING`,
`INDEXED`, `FAILED`, `REMOVED`) and `index_attempts` hold its state; a partial index on
`PENDING` serves the beat. `save_chat_artifact` sets `PENDING` with no
attempts, and the publish operation
(`tools/tool_implementations/sandbox/artifact_operations.py:publish`)
sends the indexing task after its commit
(`indexing/chat_artifact_index.py:send_chat_artifact_index_tasks`). A failed
publish makes the artifacts it keeps `PENDING` again, since the beat may have
indexed the version it deleted. The task
`background/celery/tasks/chat_artifact_indexing/tasks.py:process_single_chat_artifact`
runs on the user file processing queue: it counts a pickup before the slow
work (`db/chat.py:start_chat_artifact_indexing`; past
`CHAT_ARTIFACT_INDEX_MAX_ATTEMPTS` the artifact is `FAILED`), builds one
`TextSection` per page from the text cache, and writes through
`run_indexing_pipeline` with
`indexing/adapters/chat_artifact_indexing_adapter.py`. The adapter holds the
artifact's row while it writes. It writes and marks the row `INDEXED` only if
no publish (`updated_at`), newer pickup or model swap (`index_attempts`)
changed it since the pickup. The beat `check-for-chat-artifact-indexing` sends the `PENDING`
rest at low priority, at most the shared queue's room below
`USER_FILE_PROCESSING_MAX_QUEUE_DEPTH` each tick, and
`db/swap_index.py:_perform_index_swap` makes every artifact that is not
`REMOVED` `PENDING` again. A row is `INDEXED` only while its document holds
the newest available version. Rows that existed before the column started
`PENDING`, so the beat indexes them too; the rows of deleted chats started
`REMOVED`. An email change makes the owner's artifacts that are not `REMOVED`
`PENDING` (`db/users.py:reconcile_user_email__no_commit`), so their
ACL gets the new email. An artifact with nothing to index has no document
and is never `INDEXED`: a chat delete makes the chat's artifacts `REMOVED`,
outside the beat's partial index, and one with no available version ends `FAILED`
after its pickups. The text cache is `ARTIFACT_TEXT_FILE_PREFIX` + `file_id`
(`FileOrigin.PLAINTEXT_CACHE`), written by
`file_store/utils.py:get_or_extract_artifact_text`, the one entry point for
a version's text. It extracts with
`file_processing/extract_file_text.py:extract_text_pages` (PDF pages,
PowerPoint slides, spreadsheet sheets; any other file as one text; no image
captions), ends each page with a form feed, and keeps at most 10 M characters
of a file up to 50 MiB. A version's file never changes
([[#file-id-write-once]]), so its cached text never goes stale. The sandbox
tools `library_read` and `library_find` ([[code-execution]]) read it.
`library_search` (and the `artifact` tool's list with a
query) searches these documents with `attached_document_ids` set to the
artifacts that its database query keeps, with no ACL, and reports
`content_indexed` from `index_status` ([[code-execution]]).

**Serving.** `server/query_and_chat/chat_backend.py:fetch_chat_file` resolves
the id, calls `backend/onyx/access/access.py:user_can_access_chat_file`, and
streams the blob. It sends `Content-Disposition: attachment` unless
`file_store/serving.py` allows the type inline. It caches for a year with an
ETag on the file id, because a file id never changes content
([[#file-id-write-once]]). With `?parsed=true`, a spreadsheet returns a JSON
preview. With `?preview=pdf`, a PowerPoint or Word file returns only the PDF
that its preview row links, and the GET never writes:
`ChatArtifactVersion.preview_file_id` or `UserFile.preview_file_id`
(`chat/file_preview.py:resolve_chat_file_preview` finds the row; the route
streams the link, or returns 409 `PREVIEW_NOT_READY` when the row has none).
`GET /chat/sessions/{chat_session_id}/files/{file_id}`
(`server/query_and_chat/chat_backend.py:fetch_chat_session_file`) serves the
original file with the same headers and caching, but takes no `parsed` or
`preview` option. It is for agents behind MCP servers that got the IDs from
the chat. It serves only a file of that chat: an attachment of its messages on
any branch, a project file, or a file of the chat's agent while the chat's
owner can use the agent (`backend/onyx/db/persona.py:user_can_access_persona`, also for a
holder of the grant) (`chat/files.py:chat_session_stored_file_ids`), or a
tool output file stamped with exactly that chat or a file that the chat
published (`db/access.py:is_chat_output_file_of_session`; not an unstamped
file or one of another chat), also during the turn that made it. After that turn, the
answer lists the tool file as an attachment of its message. The
route needs `read:chat`. The chat's owner and a holder of
`read:mcp_chat_files` get every file. The permission counts only as an
explicit group grant (`auth/permissions.py:has_explicit_permission`): admin
rights do not include it. Scoped PATs cannot carry it, so it works with a
full-access PAT or an API key. A reader of a publicly shared chat gets only
the attachments, the stamped tool output files and the files that the chat
published, as on `/chat/file/{file_id}`. After the `read:chat` check,
every refusal is a 404. The download's audit event names the chat session.
`POST /chat/file/{file_id}/preview` (`server/query_and_chat/chat_backend.py:make_chat_file_preview`,
the same access check) returns the linked PDF, or converts the file and links
the result (`chat/file_preview.py:convert_chat_file_preview_pdf`, which owns
the flow; the route maps its errors), with `Cache-Control: private, no-store`
and no ETag. The preview row is the file's artifact version, else the oldest
of its user files that is not being deleted, whichever id the request used
(`db/chat.py:get_chat_file_preview_row`, on `ix_user_file_file_id`: user
files can share one file, so `user_file.file_id` is not unique), and the
link updates that row by its key. The type is the record's MIME type when
it converts, else the one that `guess_mime_type` gives the name. The
conversion runs only in the sandbox of the file's owner
(`ChatArtifact.user_id` or `UserFile.user_id`), whoever asks, so a reader
cannot plant a preview and the PDF has the trust of the file; a publish
converts in the publisher's sandbox, who is the owner. It runs
`render_preview` from bytes, at most 20 MiB, without the first page, in a
30 s budget from when the VM runs, and the flow saves the PDF and links it
(`link_chat_file_preview`, only when the row has none, so a concurrent
conversion returns and then deletes its own copy; a link that raises deletes
it too). Both requests return 422 `PREVIEW_UNAVAILABLE` for another type or
a file that no row owns (an output of the removed Python tool) or a user file that is being
deleted. The POST also returns 422 for a larger file, a file that the
converter rejects or does not convert within the budget, a PDF over
`RENDER_PREVIEW_MAX_PDF_BYTES` or a deployment with no harness sandbox, and
503 when the sandbox cannot start or be reached; other failures are 500.
None of them is stored. The access check is the
source file's; no branch of `user_can_access_chat_file` admits the preview's
own id, so `/chat/file/{preview id}` is a 404.

---

## Contracts and traps

1. `read-check-404` **Every read checks the acting user, and denial is a
   404.** `backend/onyx/access/access.py:user_can_access_chat_file` admits, in order: the file owner;
   readers of an agent the file is attached to; readers of a session whose
   `ChatMessage.files` lists it; readers of the session of a chat output file
   (`configs/constants.py:CHAT_OUTPUT_FILE_ORIGINS`: the session stamped on a
   generated image, the artifact's session of a published file and of its
   thumbnail, which `db/access.py:get_chat_output_file_owner` decides for
   every caller, matching either version column);
   and the document ACL for connector files. A new kind of file must fit
   one of these branches, or nobody can read it.
   `FileStore.presign_download` checks no user: a caller that hands a URL to
   anyone else must authorize first.
2. `generated-file-session-stamp` **Every generated image must carry the
   session stamp, and every published file its artifact version.** A
   `chat_session_id` in the `file_metadata` of a `CHAT_IMAGE_GEN` file gives
   the file to every reader of that session: its owner, and everyone while
   it is shared as `PUBLIC`. On any other origin the stamp grants nothing. A
   `CHAT_IMAGE_GEN` file with no stamp is open to every signed-in user
   (`backend/onyx/access/access.py:user_can_access_chat_file`). Unstamped
   generated images depend on this, so the open branch must stay. A new writer
   that forgets the stamp creates an open file, and nothing fails. Save
   through `file_store/utils.py:save_chat_output_file`, which stamps the
   file. A `CHAT_ARTIFACT` file, and a `CHAT_ARTIFACT_THUMBNAIL` file,
   gets its chat from its version's artifact instead. Without a version, only a saved message that lists the file
   gives access to it (`db/access.py:user_can_access_chat_message_file`), and
   the chat's file list leaves it out. Save it through
   `db/chat.py:save_chat_artifact`.
3. `say-which-id` **Say which id you mean.** A new route or tool that accepts
   "a file id" must state whether it is a blob id or a `UserFile.id`. Pass a
   `UserFile.id` to `FileStore.read_file` and you get "not found" for a file
   that exists.
4. `index-inline-share-id` **Index and inline paths share the
   `UserFile.id`.** `background/celery/tasks/user_file_processing/tasks.py:_load_user_file_documents` sets the document id to
   `str(UserFile.id)`, and inline context cites the same id. Citations survive
   when a project crosses the fit limit ([[projects]]).
5. `delete-order` **Delete in order: index, blobs, row.**
   `background/celery/tasks/user_file_processing/tasks.py:delete_user_file_impl` deletes the preview PDF, the blob and the
   plaintext, and keeps the row when a blob delete fails, because the
   row is the only handle a retry has. Blob deletes use
   `error_on_missing=False`, so a retry after a partial delete is safe.
   `server/features/projects/api.py:delete_user_file` refuses while any project or agent link exists and
   returns `has_associations=True` with a 200, not an error.
6. `file-id-write-once` **A file id is write-once.** On S3, GCS and Azure,
   `change_file_id` repoints the `FileRecord` and leaves the object at its old
   key. A later `save_file` with the old id overwrites the object that the
   renamed record still reads. The Postgres store moves the `FileContent` row
   instead. Both `change_file_id` and `delete_file` lock the record, and
   `change_file_id` returns false when a delete won. The serving cache also
   assumes immutable content.
7. `upload-rejects-indexing-does-not` **Upload rejects what extraction cannot
   read; indexing does not.**
   `server/features/projects/projects_file_utils.py:categorize_uploaded_files` rejects a file with
   empty extracted text, except a PDF or DOCX with embedded images when image
   analysis is on. A code or script file
   (`file_processing/file_types.py:OnyxFileExtensions.SANDBOX_ONLY_EXTENSIONS`,
   for example `.py`, `.ts`, `.sh`) must be text. Upload marks it `SKIPPED`, so
   it is never indexed. The sets that connectors index do not include these
   extensions. `file_processing/extract_file_text.py:_extract_text_and_images`
   catches every parser error and returns empty text. A parser crash during
   indexing can therefore give a `COMPLETED` file with no content, not
   `FAILED`: the chunker emits one empty chunk for an empty document
   (`indexing/chunking/document_chunker.py:DocumentChunker`).
8. `sync-flags-drive-chunk-metadata` **Sync flags drive chunk metadata.**
   Link, unlink and agent audience changes set `needs_project_sync` or
   `needs_persona_sync`. `background/celery/tasks/user_file_processing/tasks.py:project_sync_user_file_impl` rewrites
   `project_ids`, `persona_ids` and the ACL in place, with no new embedding.
   The beat task picks up only `COMPLETED` files. A file linked during
   processing gets its ids from the indexing adapter
   (`db/user_file.py:fetch_user_project_ids_for_user_files`). With a vector
   DB, the sync clears the flags under the row lock only when the file's
   projects, personas and access still match what it wrote. A change during
   its index update keeps the flags up for the next run. With
   `DISABLE_VECTOR_DB`, it clears them at once.
9. `no-session-across-file-reads` **Do not hold an ORM session across file
   reads.** `db/user_file.py:capture_user_file_metadata` copies context file
   fields into `UserFileMetadata`, and `db/user_file.py:prepare_chat_file_inputs`
   copies each attachment's token count and processing status, before the turn
   closes its session. `file_store/utils.py:load_in_memory_chat_files` and
   `chat/files.py:load_chat_files` read blobs from those values only. The tasks
   use short read sessions and run index and blob I/O with no connection held.
10. `disable-vector-db-paths` **`DISABLE_VECTOR_DB` changes three paths.**
    Processing stores plaintext with no chunks, overflow files go to
    `FileReaderTool` (available only in this mode, except that a turn with
    an MCP tool or a saved tool file always gets it; see
    [[mcp-and-custom-tools]]), and upload, delete and
    sync run as in-request `BackgroundTasks`, not Celery tasks.
11. `unstructured-key-changes-extraction` **An Unstructured API key changes
    every extraction.** When an admin sets the key (Admin > Document
    Processing; stored in the KV store by `file_processing/unstructured.py`),
    `file_processing/extract_file_text.py:extract_file_text` and
    `_extract_text_and_images` both send the file to
    the Unstructured service before any local parser. This covers uploads and
    connector and user-file indexing. File bytes leave the deployment. On
    success, `_extract_text_and_images` returns no embedded images and no
    metadata, so image analysis, PDF metadata and per-file `ONYX_METADATA` do
    nothing. An Unstructured error falls back to the local parsers.
12. `checkpoint-file-is-blob-id` **A saved run file keeps only a blob id.**
    `tools/file_snapshot.py:SavedChatFile.capture` drops the bytes of a
    `ChatFile` that has a `file_id`, and
    `tools/file_snapshot.py:SavedContextFiles.capture` keeps only the blob id
    of each project or agent context image. `restore` reads these ids from the
    file store with no access check and no `UserFile` lookup. A
    `ChatFile.file_id` must be a `FileRecord.file_id` the run may read, never
    a `UserFile.id` ([[#say-which-id]]). File deletion does not check for
    these references. If a user deletes a context file while a run is
    suspended, the resumed run fails when it loads that image. Inline bytes become
    `agent-checkpoint/<root session id>/<sha256>` blobs with
    `FileOrigin.OTHER` and no `UserFile`
    (`chat/restoration.py:persist_checkpoint_files`). The dumps of parked code
    mode programs use `agent-checkpoint/<root session id>/<unique id>`
    instead, and the checkpoint row that saved them deletes them when it ends
    or is replaced; session hard delete removes every blob by that prefix
    ([[chat-persistence#checkpoints-for-approvals]]).
13. `artifact-cleanup-levels` **A published file has two cleanup levels.**
    Per version, `db/chat.py:delete_chat_artifact_files` deletes the
    thumbnail and the preview PDF, then the text cache, then the file. Per artifact, the search
    document goes after the commit that removes the artifact row or deletes
    its chat or owner
    (`indexing/chat_artifact_index.py:delete_chat_artifacts_from_index`, a
    plain delete: a write that committed within the second before it can
    leave owner-only chunks). The chat delete functions return the artifact
    ids, and their callers delete after the commit: the chat delete routes
    (soft and hard), the chat retention task and the clean-up of a failed
    publish. The user delete collects the ids, and each version's files
    under its row lock (`lock_chat_artifact_version_files`), in
    `db/users.py:delete_user_from_db__no_commit` before the cascade from
    the user removes the rows, and deletes both in `finish_user_delete`
    (the files with the user's other files), which the admin delete
    (`db/users.py:delete_user_from_db`) and the auth delete
    (`backend/onyx/auth/users.py:UserManager.delete`) run after their commit. The index delete is not
    in the per-version cleanup, because a failed publish that drops one
    version must keep a live artifact's document. A new path that removes
    artifact rows, or hides their chat, must call it after its commit, or the
    owner's ordinary search keeps finding the file.
14. `minio-dual-store` **While `S3_LEGACY_ENDPOINT_URL` is set, the S3 store
    serves two stores.** A deployment that upgrades from the bundled MinIO
    keeps it as a second, read-fallback store. `S3BackedFileStore` writes and
    deletes in both
    (`file_store/file_store.py:S3BackedFileStore._put_legacy_object`,
    `file_store/file_store.py:S3BackedFileStore._delete_legacy_object`), and a
    read that misses the main store falls back to MinIO
    (`file_store/file_store.py:S3BackedFileStore._with_legacy_fallback`). A
    failed MinIO write leaves an out-of-sync marker for
    `python -m onyx.file_store.legacy_copy`. A new method that writes, deletes
    or reads objects must use the same helpers, or files written before the
    upgrade disappear. A presigned upload skips the dual write, so its finalize
    leaves the marker instead
    (`file_store/file_store.py:S3BackedFileStore._on_presigned_upload_finalized`),
    and a file only in MinIO gets no download URL.
15. `page-reader-check` **Every route that a reader of a hosted page calls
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
    the call names `version`: a share opens the page as it is at the time of
    the read, and an earlier version can hold what the owner removed before
    the share. A user with no
    share gets the same 404 as for no page, so a link cannot probe.
16. `page-comments-outside-frame` **The comments of a hosted page never reach
    the page's frame.** The comment routes serve the Onyx page, which shows
    the comments beside the frame. The page's code is not trusted. It runs
    in a frame with no session, and the messages that a page sends have none
    for comments (`web/lib/shared/src/widgets/page.ts:toPageMessage`). A
    frame message that reads or writes comments would let a page read them,
    or write as the user who has the page open.

---

## Decisions

- **Index every indexable file at upload.** A project that grows past the fit
  limit, or a smaller-context model, needs no new indexing.
- **Generated files have no `UserFile` row.** They belong to a chat session,
  not to a user's file library, so access follows the session.
- **A 404 for denial.** A caller cannot learn that a file exists in another
  account.

---

## Known issues

- **Orphaned blobs from a failed upload stay.** `create_user_files` writes the
  blobs, then the rows. No task deletes a `USER_FILE` blob or `FileRecord`
  that no `UserFile` references.
- **Custom tool output has no session stamp.**
  `tools/tool_implementations/api_app/rest_tool.py` saves response files as
  `FileOrigin.CHAT_UPLOAD` with no session. Such a file can be read only
  through the `ChatMessage.files` branch of [[#read-check-404]].
- **Agent files ignore group shares when served.** See
  [[agents-personas]] Known issues.

---

## Dependencies

- [[indexing-pipeline]]: `run_indexing_pipeline` for user files and
  published files.
- [[document-index]]: stores and filters the chunks.
- [[llm-providers]]: tokenizers and the vision model for embedded images.
- [[background-jobs]]: the user-file processing, sync and delete workers.
- [[access-control]]: the connector-file branch of the read check.
- [[editions-and-gating]]: the tier check and the Community refusal of a
  hosted page's group shares.

---

## Recipes

- `add-file-type` **Add a file type.** Copy `.epub`: it sits in
  `file_processing/file_types.py:OnyxFileExtensions` and has a branch in both
  `extract_file_text_locally` and `_extract_text_and_images`. List the current types
  in `OnyxFileExtensions`. Then check the upload branch in
  `categorize_uploaded_files` ([[#upload-rejects-indexing-does-not]]).
- `add-generated-file-writer` **Add a generated-file writer.** Copy `file_store/utils.py:save_file_from_base64`:
  save through `file_store/utils.py:save_chat_output_file`
  ([[#generated-file-session-stamp]]). List
  the current writers with `git grep -n "save_chat_output_file(" backend/onyx`.
- `add-storage-backend` **Add a storage backend.** Copy `file_store/gcs_file_store.py`. List the
  current backends in `file_store/file_store.py:get_default_file_store`.
  Implement every `FileStore` method, write the record through
  `upsert_filerecord` so incognito blobs get their cleanup stamp, and keep
  [[#file-id-write-once]]. An object-store backend subclasses
  `PresignableFileStore` and implements its signing hooks, because the Craft
  Firecracker runtime will move files through presigned URLs. Override
  `FileStore.is_transient_error` for the service's throttling and connection
  errors, so a chat run that parks retries them instead of ending.
- `investigate-file-404` **Investigate a 404 on `/chat/file/{file_id}`.** Find which id the caller
  sent ([[#say-which-id]]). Then walk the branches of
  `user_can_access_chat_file` in order for that user: `user_file.user_id`,
  agent links, `chat_message.files`, the `chat_session_id` in
  `file_record.file_metadata` (a published file: its version's artifact),
  and the connector document ACL.
- `investigate-file-processing` **Investigate a file stuck in processing, or
  `COMPLETED` with no answers.**
  Read `user_file.status`, `chunk_count` and the sync flags. Search the
  user-file processing worker log for the `UserFile.id`. A `COMPLETED` file
  with one chunk usually means extraction returned empty text
  ([[#upload-rejects-indexing-does-not]]).

---

## Verification

- `backend/tests/unit/onyx/file_processing/` covers extraction.
  `backend/tests/unit/onyx/server/` (the `test_projects_file_utils` and
  `test_upload_files` modules) covers upload rejection.
- `backend/tests/external_dependency_unit/file_store/` covers the backends,
  the MinIO compatibility store and generated-file access.
- `backend/tests/external_dependency_unit/indexing/test_chat_artifact_indexing.py`
  covers published file indexing and the text cache, and
  `backend/tests/external_dependency_unit/opensearch/test_chat_artifact_search.py`
  covers their search access and deletes.
- `backend/tests/integration/tests/projects/` covers upload, link and delete.
- By hand: as a second user, request another user's upload and generated image
  through `/chat/file/{file_id}`. Both must return 404 unless the session is
  shared as public.
