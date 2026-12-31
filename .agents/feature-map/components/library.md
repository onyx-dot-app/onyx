# Library

> Each user's My files drive: folders and files (the chat files that the user saves to the Library and the files the user uploads), with versions and a Searchable switch, reachable only by the owner and the owner's chats and agents; a reader of a chat can also read the versions that the chat made. This component owns the folder tree, the owner check, the delete of items, and the `/library` API and pages; the file rows, blobs and their search documents belong to [[file-store-and-user-files]].

**Verified against:** `9508dd0b0c` (2026-12-03)
**Edition:** CE.

---

## User experience

- **A user** opens **Library** in the app rail and always lands on the
  Library home (`/app/library`, the sidebar's Home tab): a name search
  (`GET /library/search`, Ctrl/⌘+P focuses it; names only, each word of the
  query in any order, where each character that is not a letter or digit
  splits words and stopwords drop out, the same terms as the name ranking of
  `library_search` (`db/chat_artifact_sql.py:search_terms`,
  `db/library_listing.py:search_names`), and a miss offers
  a new chat with the term, `useNewSessionLink`), the New menu into My files,
  Suggested as small cards (`LibrarySuggested`),
  and the Recent table (the files they opened or saved a version of,
  `GET /library/recent`). The home, My files and a folder have one header row
  (`LibraryPageHeader`): the title, or a folder's path in its place
  (`Breadcrumb` `heading`), then the name search and New. The search is on all
  three pages (`LibrarySearchResults`) and always covers the whole Library.
  My files and a folder show their folders as tiles (`LibraryFolderTiles`)
  over a table of their files; past `LIBRARY_SUBFOLDERS_MAX` folders the
  table lists both, with pages. A table row (`LibraryTable`) shows the folder
  on the home and in results, the date with who made the newest version, the
  size, and an Ask Onyx button on hover. The sidebar lists the top folders
  under My files and selects the one that holds the open folder or file
  (`lib/library/hooks.ts:useCurrentTopFolderId`). A file page has no header
  bar: its version chip, Ask Onyx and "…" menu go into the end of the tab
  strip (`LibraryFileHeader` through `LibraryTabActions`), its tab has its
  name, and Details has the location with Open folder. The document shows its
  title and one meta line ("Drafted by Onyx for you · Dec 16"), not the
  location or version again. On a phone a switch under the search goes between Home and My
  files (`sections/library/LibraryViewSwitch.tsx`; the
  sidebar and the switch read `lib/library/hooks.ts:useCurrentLibraryView`). My files, their own drive
  of folders and files, is `/app/library/my-files`. There is no Shared with
  me: an item belongs only to its drive's owner. List rows carry `location` (the
  path to the parent, the breadcrumb rule), the newest version's
  thumbnail and author (`db/library_listing.py:with_row_details`, batched).
  There is no Trash. The removed `/app/library/all`, `/app/library/recent`,
  `/app/library/trash` and `/app/library/shared` pages redirect to the home
  (`web/next.config.js`). Any other unknown path
  under `/app/library` shows a Library not-found page
  (`app/app/library/[...unknown]`); without it the root not-found sends the
  user to login and then to chat. The rail's
  Library tab ignores its remembered place
  (`lib/sidebar/hooks.ts:HOME_ONLY_WINDOWS`), and that place is only a list
  or folder page (`PLACE_PAGES`), for the tab strip's Library tab. The
  `LIBRARY_ENABLED` env var (off by default) turns every Library surface on or
  off together; no workspace setting does ([[#library-enabled-gates-all]]).
- **A user opens files in tabs.** A strip above every Library page
  (`sections/library/LibraryTabs.tsx`, mounted in `app/app/library/layout.tsx`)
  has a pinned Library tab, which returns to the Library window's place (the
  last list or folder page in this browser tab), and one closable tab per
  opened file. The URL picks the active tab. A new tab opens after the active
  one; closing the active tab goes to its right neighbor, else its left one.
  The tabs and their most-recent-first history live in localStorage per user
  (`lib/library/tabs.ts`, on `lib/outputPanel/tabs.ts`, at most 20),
  and their names come from the file read, which records no Recent view.
- **Two states: scratch and artifact.** Only a tool call keeps a file. A
  publish (`artifact_operations.publish`, also of a path whose file has no new
  version) and every new `library_write` document put the file at the top of
  My files (`_keep_in_library`), for a chat and a scheduled run alike, except
  for a user with no Library or with the Library off. Any other VM file is
  scratch: an answer can link it (a relative path, a bare file name such as
  `counts.csv`, or a path in the chat's workspace;
  `lib/chat/artifactLink.ts:parseVmLink`, `MemoizedLink`), and the link opens
  `GET /chat/sessions/{id}/vm-file` in a new tab, which reads the file from the
  owner's VM (`chat_backend.get_chat_vm_file`: the chat's owner only; text
  as `text/plain`, a type that a browser runs as an attachment, CSP sandbox).
  Nothing stores it. A chat file (`root_id` NULL) comes only from a publish
  with the Library off, or from before the Library: only its chat shows,
  opens and changes it, search does not index it, and a hard chat delete
  deletes it. While the Library is on, the chat artifact indexing beat (on
  Lite, the poller in the API server, `background/periodic_poller.py`) moves
  chat files into My files (`db/library_backfill.py:move_chat_files_to_library`,
  500 a tick, oldest first; only a file with a version in a live root chat of
  its owner, not of an anonymous user or service account; index
  `ix_chat_artifact_chat_file_created_at`). A save or a publish of its path
  moves one at once: `POST /library/files/{file_id}/save` (optional `folder_id`;
  the owner of the file's chat only; a file in the Library already is a
  no-op) or the agent's `save_to_library` operation, which the model calls
  only when the user asks. Both run
  `db/library_files.py:save_chat_file_to_library` (lock order root, folder,
  file; `next_free_name`; sets `folder_id`, `root_id`, `ancestor_ids`,
  `name`; PENDING; commits and queues the indexing task). The same row moves
  in, so links and versions stay; a Library file outlives its chat. Its chat
  card shows its current name and opens the file page. In the web app, a chat
  file's card and its right-panel tab show **Save to Library** to the chat's
  owner (`sections/library/LibraryChatItems.tsx:SaveToLibraryButton`,
  `lib/library/api.ts:saveToLibrary`, no folder picker): a toast names the
  saved file and opens it, and `revalidateLibrary` reads the file and the
  Library lists again, so the card then shows "Open in Library". An agent
  save shows as "Saved X to the Library" on the tool's step
  (`lib/library/savedToLibrary.ts:filesSavedToLibrary`, read by
  `CustomToolRenderer` and by settlement, which revalidates the saved
  files). A chat file's tab does not follow the Library feed
  (`lib/library/live/hooks.ts:useFollowedLibraryFile`).
- **A user uploads** files into a folder. A name clash asks Replace (a new
  version of the existing file) or Keep both ("name (2)"). Replace on a file
  that changed since the page loaded says so first. The upload rules are the
  chat upload rules without the token limit
  ([[file-store-and-user-files#upload-rejects-indexing-does-not]]).
- **The file page** shows a preview, Details and Versions. Versions is a list
  by day; a row opens its version and shows Compare, Open chat and Restore on
  hover (`LibraryVersionsPanel`). Restore copies an
  old version as the newest one; nothing is deleted. Compare on a version of a
  Markdown, text or code file (`lib/library/constants.ts:isLibraryTextFile`)
  opens a line diff with the version on screen, or with the newest for the
  version on screen (`sections/library/LibraryVersionCompare.tsx`, the chat
  `DiffBody`). A version gives `chat_id` only when the viewer can read its
  chat (`db/library_views.py:version_views`, the `origin_chat_id` rule); the
  Versions tab shows Open chat for it, and "Drafted by Onyx" in the heading
  links to it. An Onyx version with no `on_behalf_of` names the file owner,
  who is the viewer (`lib/library/hooks.ts:useLibraryViewer`), and the viewer
  shows as "you" (`lib/library/labelHooks.ts:useLibraryVersionMaker`, one
  resolver that the Versions tab, the live notice, the page meta and the
  Library home rows word). Ask Onyx opens a new chat with the file attached
  (`?artifactId=`, `lib/library/askOnyx.ts:askOnyxLink`) and open in the
  right panel (`useOpenArtifactFromUrl` with `newSession`;
  `lib/library/hooks.ts:useNewSessionLibraryFile` attaches the fetched file by
  its Library name; the store's `newChatRightPanel` goes to the first
  send's session): the composer
  holds it as a `library_file` mention beside the uploaded files and shows
  it as a card (`lib/library/attachmentHooks.ts`,
  `sections/library/LibraryChatItems.tsx:LibraryAttachmentChip`); a link
  that waits for its file holds the composer (`views/AppPage.tsx:linkContent`),
  so text typed in the wait stays and the file joins it. Up and Down recall a
  sent message's Library items with its text. The `@`
  menu attaches a file or folder the same way (its rows narrow on the client
  with the server's terms, `lib/library/searchTerms.ts:librarySearchTerms`),
  a message with only Library items sends, and a sent message shows
  each as a `LibraryAttachmentCard`. `accept_picks`
  records it when the user owns the file (`db/library_files.py:
  attachable_files`), and history gives the model a `<library_file>` message
  with the file's url (`chat/models.py:mention_messages`). A link to a version is
  `?version=N`; an older version gets a bar above the preview with Restore
  this version and Open newest (`LibraryOlderVersionBar`). The page holds
  one `useRestoreLibraryVersion` for the bar, the Versions tab and the live
  notice, so a busy or stale restore shows in each. Old links (`/app/artifacts/<id>`) redirect to the file page
  when the reader owns the Library file; anyone else goes to the owning chat
  or its shared view, or stays on the link page (a file-only viewer).
- **Delete** deletes the items at once and for good, after the person
  confirms: a folder with everything in it, every version, the blobs and
  the search documents (`POST /library/delete`). The user must own every
  item, or nothing is deleted. Nothing can restore a deleted item. A folder
  delete closes the open tabs of the files that it took: the route gives
  their ids (`DeletedItems.file_ids`), and
  `sections/library/useLibraryItemActions.tsx` closes those tabs and drops
  their cached reads (`revalidateLibrary` `goneFileIds`).
- **Row menu and Move.** A right-click on a row opens the row's own "..."
  menu at the pointer (`sections/library/LibraryRowMenu.tsx`, which the table and the folder
  tiles share; Opal Table `onRowContextMenu`). The Move dialog moves one item and picks one folder
  with a radio (Opal Table single-select); its toast has Open folder and
  Undo, and Undo moves the item back to the source folder (`MoveDialog`).
- **Searchable** (on by default) on a file or folder decides whether search
  and chat find the file's content. When it is off, `library_search` can
  still give the owner's file by its name. Each view gives the effective value: `searchable`
  is off when the item's own flag or a folder above it is off
  (`hidden_from_search`, `folder_hidden_from_search` in list rows). The
  file and folder views and each list row name the nearest such folder in
  `searchable_off_by_folder` (`db/library_views.py:hiding_folder`, and
  `with_row_details` with one query for a whole page). A new file's own
  flag is on; it does not copy its folder's flag, so turning the folder on
  again shows the file. The web reads `searchable_off_by_folder` first: the
  row menu (`useLibraryItemActions`), which the file page also builds
  (`LibraryFilePage` `fileRow`), shows the switch off and disabled with the
  folder's name, and the Details tab (`LibraryFileDrawer`) names the folder.
- **Another user** who opens a link gets "Not found", the same answer as
  for an item that does not exist ([[#denial-shape]]). Admins get no
  access. There is no sharing. This is the rule of the `/library` routes. An
  artifact link also opens for a signed-in user who does not own the file,
  when they can read the chat that made that version
  (`db/library_versions.py:can_read_library_version`).
- **An admin who deletes a user** deletes the user's drives.

---

## Scope

This component owns the Library tree (drive roots, folders, the placement
columns of a file), the owner check, the recent (All) and name
search lists, the delete of items, Searchable, the Library upload and version routes, the `/library` API and
the web pages under `/app/library`.

Neighbours own the rest:
- [[file-store-and-user-files]]: the published file rows and versions, the
  save that writes them, blobs, text extraction, search indexing and the
  `/chat/file` serving route with its read check.
- [[chat-persistence]]: the chat delete paths and which chat made a version.
- [[code-execution]]: the sandbox `library_*` tools that publish, list,
  read, rename and delete files for the model.
- [[access-control]]: the search ACL; a Library file's ACL is its owner's email.
- [[auth-and-identity]]: the user delete that calls the drive delete.

---

## Architecture

**One table for files.** A Library file is a `ChatArtifact` row with
`folder_id`, `root_id` and `ancestor_ids` set; its versions are
`ChatArtifactVersion` rows; a chat file is the same row with `root_id`
NULL (`db/chat_artifact_sql.py:chat_file_of`). A folder is a `LibraryFolder`; a drive root is a
folder with no parent and an `owner_user_id` (one per user,
`db/library_roots.py:ensure_my_files_root`, with a deterministic id).
`GET /library/drives` only reads it; `POST /library/drives` makes it when it
does not exist (`create_drives`), and `lib/library/hooks.ts:useLibraryDrives`
calls the POST when the GET is empty. A save to the Library also makes it. Both
tables carry `ancestor_ids` (root first, self excluded) so a subtree is one
GIN containment test (`db/library_access.py:under_folder`,
`db/library_access.py:files_in_subtree`).

**Database modules.** `db/library_folders.py` writes the tree (create,
rename, move, Searchable); `db/library_delete.py` deletes items and a
deleted user's drives; `db/library_files.py` writes files (uploads,
restore, Recent); `db/library_versions.py` lists versions and holds the
version rule; `db/library_listing.py` gives pages of `LibraryChild` rows;
`db/library_views.py` builds the API views. `db/library_locks.py` holds the
lock order (and `lock_folder`) and `db/library_access.py` the owner check.
`db/library_placement.py` decides where a save of
`db/chat.py:save_chat_artifact` puts a file, and takes its owner and folder
locks.

**Owner check.** An item belongs to the owner of its drive root
(`LibraryFolder.owner_user_id`). `db/library_access.py:owned_items` gives
the items of a request that the user owns, in one query per kind;
`owns_library_item` is the same rule as a SQL filter for lists and search.
Anonymous and limited users own nothing (`has_no_library_access`). Every
route and every db function that takes a `user` checks the owner itself;
`require_owned_item(s)` raises NOT_FOUND (`item_not_found`) for an item of
another user, the same as for an unknown ID.

**Write flow.** A route checks the owner, calls one db helper that locks
and writes, commits, and then sends index work:

```
api.py route
  require_owned_item(s) / *_for_user       owner check under the drive root lock
  db/library_folders.py helper             lock roots, folders parent first, files
  db_session.commit()
  indexing/chat_artifact_index.py          apply_searchable_change, delete docs,
                                           or send_chat_artifact_index_tasks
```

A move never changes who can find a file: the owner's drive holds the
whole subtree, and the search ACL is the owner's email. A move only queues
or removes files that a Searchable folder hides (`_reindex_moved`).

**Delete.** `server/features/library/api.py:delete_library_items` (`POST
/library/delete`) calls `db/library_delete.py:require_deletable_items`,
which locks the roots and needs the user to own every item, commits, then calls
`purge_items`. `purge_items` hard-deletes in its own sessions: file blobs
and rows (`db/chat.py:delete_chat_artifact`), then folders bottom-up, then
search documents. It runs up to three rounds, so a
file that a save adds to a folder meanwhile goes too. Before the folders
go, `_delete_folders_if_empty` locks the whole subtree with
`lock_subtrees`, so a folder that a create adds meanwhile, and a save into
it, is in the empty check. A deleted file's chat
path is free, so a later publish at that path makes a new file. The
model's `library_manage_library` delete calls the same `purge_items` after
the user approves.

**User delete.** `db/users.py:delete_user_from_db__no_commit` calls
`ensure_my_files_root`, `lock_user_drives`, then the file and version
locks, then `delete_user_drives__no_commit`, all in the user delete
transaction. Blobs and search documents go after the commit in
`db/users.py:finish_user_delete`.

**Web.** Pages under `app/app/library/` have one guard: the layout redirects to
`/app` when the settings say that the Library is off. Data and page hooks are in
`lib/library/hooks.ts` (a paged list keeps its previous page only for the
same folder or search term), the SWR keys in `lib/swr-keys.ts`, the hooks that name
people, places and times in `lib/library/labelHooks.ts`, the tab hooks in
`lib/library/tabsHooks.ts` and the live hooks in `lib/library/live/hooks.ts`.
`lib/library/constants.ts:isLibraryItemGone` (404, 403, 422) decides when a
file or folder shows as not there. Hooks that render (the row actions
`sections/library/useLibraryItemActions.tsx`, the New menu
`sections/library/LibraryNewMenu.tsx:useLibraryNewActions`) stay beside their sections;
uploads run through `sections/library/useLibraryUploads.tsx`, whose
`LibraryUploadsProvider` is mounted in `layouts/chromes/AppShell.tsx`, which
also wraps the admin pages, not in the Library layout. The
proxy redirect of artifact links is `lib/library/artifactRedirect.ts`; it and
the link page share `lib/chat/artifactLink.ts:artifactLinkDestination`.

**Co-editing (the feed route and the agent's Library tools are its surfaces).**
The tools save each new version of an existing file through the submit
function (a replace, a publish to a file that exists, a restore, an
update, `library_edit`, which edits a Markdown or text file with no
sandbox copy from the version that the model names, and `library_write`, which
saves the whole text of a new version the same way; a forced publish of the
artifact tool overwrites with no merge), mark the checkout at a path pending before a copy writes it, record a
checkout after each copy and after a publish that makes a new file (see [[code-execution]],
`backend/onyx/tools/tool_implementations/sandbox/library_coedit.py`).
`backend/onyx/library/collab/` holds the submit function (below) and pure
logic with no DB access or I/O: the merge core, and the file formats
(`backend/onyx/library/collab/formats/base.py:FileFormat`, found through
`backend/onyx/library/collab/formats/registry.py:format_for`). Only a
format reads the content of a file. Markdown and plain text merge by
lines (`backend/onyx/library/collab/formats/text.py`); nothing merges inside
a line. A key of their change lists and conflicts is a line range,
`lines:<first line>+<line count>`. `xlsx`, `docx` and `pptx`
(`backend/onyx/library/collab/formats/ooxml.py`) do not merge: they check the
zip package and report one change for the whole file. A list of the cells,
paragraphs and slides that changed is later work. The extension of a file selects its
format; the MIME type counts only for a name with no extension, so a save by
the submit function keeps the newest version's type for such a name
(`file_store/utils.py:chat_output_file_type`). Its state is
`library_checkout` (the version a chat copied into its sandbox, by root chat
and sandbox path) and the `change_*` columns of `chat_artifact_version` (what a
saved version changed; `db/library_changes.py`). Read and write `library_checkout` only through
`backend/onyx/db/library_checkouts.py` (it normalizes the sandbox path).
Each turn with Library tools (`ChatTurnSetup.library_coedit`) lists the chat's Library files in
the prompt, after the chat's files
(`backend/onyx/chat/files.py:build_chat_files_prompt`, `LIBRARY_FILES_PROMPT`; the chat's files
leave out each version of a listed Library file, so the model sees each file once): the checkouts
with their VM paths, then the files that the chat published with no checkout, such as the
documents of `library_write`. A turn with no VM (only the document tools) gets no VM path. So the
model saves a change to a file as a new version and not as a new file.
`backend/onyx/db/library_changes.py` writes and reads the change rows and the feed
(`list_file_feed`). The user that Onyx saved a version for is
`ChatArtifactVersion.on_behalf_of_user_id`, the one record of the writer.
`backend/onyx/db/chat.py:save_chat_artifact` sets it in the save mode "Onyx
for a user" (`on_behalf`, a `backend/onyx/db/library_on_behalf.py:OnBehalfSave`):
it locks the file row, checks that the active user owns the file, leaves
`created_by_user_id` NULL so the version shows as made by Onyx, and writes the change columns
from `db/library_changes.py:change_values` in the insert of the version. The chat of the save must be a live root chat of that user.
The versions list gives the user as `LibraryVersionView.on_behalf_of`.
`backend/onyx/library/collab/submit.py:submit` is the one entry for an agent
write (models and refusals in `backend/onyx/library/collab/submit_models.py`, the checks
that read the database in `backend/onyx/library/collab/submit_checks.py`). The base is the checkout at the
sandbox path, else the version that the call names; with neither, the submit
is refused (`NO_BASE`), because a base that is a guess makes a save remove
the text of other writers. A submit with no path reads and writes no
checkout. Each write of a checkout row gives it a new `generation` (from the
sequence `library_checkout_generation_seq`). A submit with a path names the
generation that the caller read before it read the copy
(`SubmitRequest.checkout_generation`; None when the path has no row), and a
different one is refused (`COPY_CHANGED`) with nothing written, also in the
transaction of the save (`CheckoutChanged`). A new copy is written to the
sandbox first and then recorded (`record_checkout`, one path per
transaction); if the write fails, nothing is recorded. A publish that makes
a new file records its sandbox file with `record_checkout_if_unchanged`, which
writes only when the row at the path is the one that the caller read before
it read the bytes and is not pending. A copy marks its path pending before
its write (`mark_copy_in_flight`), so a failed write or record, or a Stop,
leaves no base. A record before the
write gives a generation for bytes that the copy does not hold, and no check
can see that. A named base that is not the
base of the checkout is `COPY_CHANGED` too. A forced save reads no base from
the checkout, but a generation that it names must be right; a forced submit
from a copy names it. Each result
that writes the row gives the new generation, and so does
`confirm_write_back`. Lock order: the file row, then the checkout row; each
checkout writer that inserts a row or changes its file locks the file row
first (`backend/onyx/db/library_checkouts.py:_lock_file`). A deadlock or a serialization
failure that still gets out of a write gives `busy` at once
(`backend/onyx/db/utils.py:is_lock_failure`); other database errors escape. It merges the content over the newest version and
saves in that mode with `expected_version`, at most `MAX_SAVE_ATTEMPTS`
times. It checks that the user owns the file before it reads a version, and
again before a result that saved nothing, because a result holds
text of the file. A merged version gets no chat tag. In a `conflict`, the
new copy holds the text of the newest version at each conflict, so a writer
that submits it unchanged removes nothing; conflicts that a result cannot
give in full are `stale`. The state of a copy is in its checkout row, and
the caller cannot change it with a value of its own. A save whose version is
the bytes of the copy moves the checkout in the transaction of the save
(`backend/onyx/db/library_checkouts.py:move_checkout_after_submit`, which
draws the new generation there; the save gives it back as
`db/library_on_behalf.py:OnBehalfSaved`). A result
with other bytes for the copy (`CopyUpdate`) makes the checkout pending: the
base stays, and the row holds the new base and the hash that the copy must
get. The submit does not touch the sandbox: the caller compares the copy
with `submitted_sha256`, writes `content`, hashes the file, and
`confirm_write_back` moves the checkout only when the chat
is a live chat of the user and the hash is the pending one; if not, it gives
None, and the caller can send it again while the row is pending. The tools
do these steps in one transaction that holds the checkout row
(`submit.write_back_under_lock`), and only while the row still has the
result's generation, so a copy to the path (`mark_copy_in_flight`) waits
and cannot write between the hash check and the write. A submit of a pending copy is
refused (`COPY_NOT_CONFIRMED`), because its base is not known; a new copy
(`record_checkout`) ends the pending state. With no sandbox path, the result
gives the bytes and the version to go on from (`content`,
`next_base_version`). The merge core puts an insert or a delete at its
leftmost place and counts changes whose places touch as one conflict. In the
text formats, a change of the writer alone joins a conflict when no line
between them is one time in the base and one time in the content
(`backend/onyx/library/collab/merge.py:_join_near_conflicts`): the copy keeps
the newest text there, and the conflict has the text of the writer. The
text formats also count each non-blank line: a merge or a conflict copy must hold a
line as many times as the changes of the two sides give, or the format
refuses (`backend/onyx/library/collab/formats/text.py:LINE_COUNT_REASON`) and
the submit gives `stale`. Thus a line that one writer moved or removed is
not twice in a result, and a line that nobody removed is not lost. The limit:
a line that one writer changed and the other writer deleted or changed, next
to a deleted or repeated line, can be kept, lost or doubled; identical non-blank
lines are never lost or doubled. The same holds for a line that a writer moved and
changed.

**Feed.** `GET /library/files/{file_id}/feed?after=N&limit=M`
(`server/features/library/api.py:get_library_file_feed`) is the route that a
viewer polls. It needs the owner through
`db/library_access.py:require_owned_item` (NOT_FOUND for another user), records no view, and answers
`Cache-Control: private, no-store`. It returns the newest available version
and the versions after `after`, oldest first, each with its change row
(`db/library_views.py:feed_view`). The view leaves out the chat of a
change; the `purpose` text is shown.

**Live file page.** The file page follows the feed
(`web/src/lib/library/live/hooks.ts:useLibraryLiveFile`). The hook
`useLibraryFeed` hides the transport: a poll each second while a version
arrived or the person used the page (pointer, key, wheel, focus) in the last
two minutes, else each five seconds (`feedPollIntervalMs`). Each poll costs
the server an auth check and a few SQL reads. The poll pauses in a hidden or
offline tab and waits longer after each error, also after a 401.
It stops after a 404
(`web/src/lib/library/live/feed.ts:isFeedStopError`), until the window gets focus or the browser is
online again; at the stop it revalidates the file key, so the page shows that
the file is not available. The page follows a version only if it
was the newest when the person opened it. The
version that it follows (the baseline) moves only when versions arrive or the
person navigates ([[#live-baseline]]). When versions arrive, the hook starts
the load of the new content from the feed entry's `file_id`
(`lib/filePreview/hooks.ts:prefetchChatFilePreview`, which the next
`useChatFilePreview` of that stored file takes; not for Word and PowerPoint),
reads the file record and writes it to the file key with `revalidate: false`
([[#live-update-no-view]]), and reads the versions list again. When the
newest version went away it reads the record too. While it follows, it reads
the record each 10 seconds (`FILE_RECORD_REFRESH_MS`), because a rename makes
no version: the name shows without a reload. A 404 on
that read revalidates the file key; another error keeps the page.
`sections/library/LibraryLiveNotice.tsx` floats over the bottom corner of the
document (absolute, so the document does not move) and shows "Onyx changed
this file" with the purpose, the version and its time, Restore of the version
that the page showed before it (`LibraryLiveEvent.seenFrom`), a
legend of the marks while they show, and the list of changes, or, for a person whose link names
the version that got older, a link to the newest version. Its `role="status"`
region holds only the text. While the page follows the newest version
(`followLive` on `sections/library/LibraryFileContent.tsx`), a version that
arrives keeps the scroll position of the paper canvas
(`sections/library/LibraryFileCanvas.tsx:ScrollCanvas`), and
Markdown and text keep the old version on screen until the new one loads.
Word files mount their view again and go back to the position after the
load; decks, PDFs and sheets go back to the top. An explicit choice of
version (the versions drawer, a `?version` link, "Open the newest version")
shows the loader and the version from the top
(`sections/library/LibraryFilePage.live.test.tsx`). The rules with no React are
in `web/src/lib/library/live/feed.ts`. The live page has no switch of its own:
`LIBRARY_ENABLED` gates it with the rest of the Library
([[#library-enabled-gates-all]]). "Onyx for <user>" in the
versions list and the meta line comes from the version data.

**Change marks.** When exactly one version arrived and the page follows
the newest version, the viewer marks the units of that version's change
list (`liveChange` on `LibraryFileContent`). After more than one version
there are no marks: they would show only the last version's changes, and
the notice says how many arrived. `web/src/lib/library/live/highlight.ts`
is the plug-in registry, keyed by the preview format; only Markdown has an
entry (xlsx and pptx wait for change lists, L7). `highlightOf` gives no
marks for a format with no entry, an entry with no change row, or a
whole-file change. The Markdown plug-in reads `lines:<first>+<count>` keys
and the anchors of removed units ([[#change-keys-untrusted]]).
`lib/library/live/rehypeChangeMarks.ts` marks (a tint and a bar at the start
edge, both out of the flow) each whole top-level block
whose source lines touch a range (a server unit is a whole block, so a
list or a table is marked whole), with a screen-reader label ("Added",
"Changed") before it. Where text was removed it puts a thin marker with a
screen-reader label, before the first block that ends at or after the
place; a removal inside a list or a table puts the marker before the whole
block. The marks go with Dismiss, the next event and an explicit choice of
version, and they wait until the new text loads.
Never marked: raw HTML (it shows as text with no element of its own),
footnote definitions (the footnotes section has no source position), the
title line (it shows above the paper), and any text with a lone CR (the
parser counts its lines differently from the server). A change list that
the server cut (`changes_total > changes.length`) marks only the listed
changes ([[#change-marks-layout]]).

---

## Contracts and traps

1. `owner-rule-two-forms` **The owner rule has two forms that must agree.**
   `db/library_access.py:owned_items` (the items of a request) and
   `db/library_access.py:owns_library_item` (a SQL filter for lists and
   search) both test that the owner of the item's drive root is the user.
   Anonymous and limited users own nothing (`has_no_library_access`). Admins
   have no branch. Change both, and run the owner and findable tests.
2. `denial-shape` **A denial never leaks an item.**
   `db/library_access.py:require_owned_item` gives NOT_FOUND ("File not
   found" or "Folder not found", no name and no ID) for an item of another
   user, a missing item and a file outside the Library alike. A new route
   must check through it or a `*_for_user` helper. Never answer 403 for a
   Library item: the status would tell that the item exists.
3. `lock-order` **Every tree writer locks in one order.** Drive roots, then
   folders parent first, then files, through `db/library_locks.py:lock_roots`
   and `db/library_locks.py:lock_folders_parent_first`. Do not write a new
   `ORDER BY` for folder locks. A rename raises CONFLICT when the item moved
   meanwhile.
4. `ancestor-ids-rewrite` **`ancestor_ids` is a copy of the tree.** A move
   rewrites it for the whole subtree in one place
   (`db/library_folders.py:_rebase_subtree`), on folders and files.
   A writer that sets `folder_id` without it breaks roles, search tags and
   the delete for that subtree. Query subtrees with `under_folder`; `= ANY`
   skips the GIN index.
5. `unhide-sets-pending` **Code that makes a file findable again must queue
   it.** `db/library_access.py:hidden_from_search` is the one rule (not
   searchable, on the file or a folder on its path). The indexing
   pickup marks hidden files `REMOVED`, and nothing re-queues them later. A
   move makes `PENDING` the `REMOVED` files that are no longer hidden
   (`db/library_folders.py:_reindex_moved`). A Searchable change returns a
   `SearchableChange` that the route applies after its commit
   (`indexing/chat_artifact_index.py:apply_searchable_change`, which also
   queues a renamed file that is still searchable, for the route and the
   agent's rename).
6. `delete-needs-owner` **A delete needs the owner of every item.**
   (`db/library_delete.py:require_deletable_items`). One item of another
   user refuses the whole request with NOT_FOUND. A drive root and a deleted
   item are 404.
7. `search-acl-is-owner` **A Library file's search ACL is its owner's
   email.** The indexing adapter writes it
   (`indexing/adapters/chat_artifact_indexing_adapter.py`), and
   `db/library_access.py:library_findable` filters search results to the
   user's own searchable files. A move or a rename needs no ACL change.
8. `purge-own-sessions` **`purge_items` opens its own sessions.** Never call
   it from a `__no_commit` path such as the user delete; that path uses
   `delete_user_drives__no_commit` and defers blobs to
   `finish_user_delete`.
9. `one-name-rule` **A file's name is one expression.** The effective name
   is `ChatArtifact.name`, else the newest version's record name. Read it
   with `db/library_names.py:file_name_select` or `effective_file_name`.
   Every writer that places a file sets `ChatArtifact.name` (the save to
   the Library sets the effective name), so the name
   checks of a folder (`name_taken`, `taken_names`) compare that column.
   Names are unique per folder ignoring case (a unique index), and `next_free_name` gives " (2)". Validate new names
   with `validate_item_name`; a file rename keeps the extension
   (`validate_file_rename`).
10. `chat-import-cycle` **`db/library_access.py` must not import
    `onyx.db.chat`.** `db/chat.py` imports it. The version rule that needs
    both lives in `db/library_versions.py`. Put new code that needs both in
    a module above them. `db/chat.py` imports `library_names`,
    `library_placement` and `library_roots` at the top, so those modules
    must not import `onyx.db.chat`; the version SQL builders they share are in the leaf
    module `db/chat_artifact_sql.py`.
11. `only-a-save-places` **A tool call or a save puts a file in the
    Library.** A publish and a new `library_write` document of any type are
    kept: the tool saves the file to the top of My files
    (`artifact_operations._keep_in_library`, `save_chat_file_to_library`),
    except for a user with no Library (`has_no_library_access`). A VM file
    that an answer only links stays scratch in the VM. Chat files from
    before the Library or from a time with the Library off move to My files
    by the indexing beat while the Library is on
    (`db/library_backfill.py`, gated on `LIBRARY_ENABLED`); a file of a deleted
    or subagent chat stays. A chat file has no search document: every change sets it REMOVED
    (`db/chat.py:_INDEX_AFTER_CHANGE`). The migration changes no rows. The
    indexing beat makes the old chat files that still have a document PENDING,
    500 a tick (`db/chat.py:mark_old_chat_file_documents_for_removal`), and the
    pickup of a chat file deletes its document (`start_chat_artifact_indexing`). The sandbox tools reach a chat file only
    from its own chat (`db/chat.py:_tool_reachable_file`, `in_chat`); a
    save for a user checks it under the row lock
    (`db/library_placement.py:require_owner_under_lock`, `chat_session_id`).
    The version rule lets a reader of a chat read every version of its chat
    files (`db/library_versions.py:chat_reader_can_read_version`).
    The rule covers files, not the transcript: a shared view shows a read,
    find or search step without the file text
    (`server/query_and_chat/chat_backend.py:_redact_shared_packet`,
    `FILE_TEXT_TOOL_NAMES`), but an answer can still quote it.
12. `library-enabled-gates-all` **One env var turns the Library and
    co-editing on or off.** `backend/onyx/configs/app_configs.py:LIBRARY_ENABLED` (off by
    default) gates every surface together: the `/library` router answers
    NOT_FOUND for every route (`server/features/library/api.py:require_library_enabled`),
    `chat/process_message.py:prepare_chat_turn` gives no `library_coedit`,
    `SandboxToolset.turn_tools` leaves out `LIBRARY_ONLY_TOOLS` (`library_edit`,
    `library_write`, `library_search`), `artifact_operations.run_operation`
    refuses a save, an edit, a write and a Library search, the tool texts,
    the tool arguments and the system prompt drop the Library parts
    (`prompts/sandbox_tools.py:LIBRARY_DESCRIPTION_PARTS`,
    `_LibraryTool.ARGUMENTS_WITHOUT_LIBRARY`,
    `CODE_FILE_LIBRARY_GUIDANCE`), `skills/chat.py:accept_picks` drops Library
    picks, `GET /chat/artifacts/{id}` gives no `library`, and the web reads
    `UserSettings.library_enabled` (the rail tab, the pages' layout redirects to
    `/app`, Save to Library, the `@` menu). The data model stays: the
    migration runs, a publish makes a chat file, the beat does not move chat
    files into the Library, chat files stay out of search, and Library files saved before stay
    stored but out of reach: search, the tools and the views skip them
    (`db/library_access.py:has_no_library_access`). Only the chat that published
    such a file still lists and reads it (`db/chat.py:_tool_reachable_file`).
    A new Library surface checks the same constant. Do not add a switch to one
    surface only. A stored settings blob with the old `library_enabled` or
    `library_coedit_enabled` key still loads; the key is ignored. The sandbox tools reach a file by ID only when the user
    owns it or it is a chat file of the calling chat
    (`tools/tool_implementations/sandbox/artifact_operations.py:_published_file`,
    through `db/library_access.py:require_owned_item` and `owns_chat_file`);
    their list gives the user's Library files and this chat's files, and
    their search gives Library files only, see [[code-execution]]. Only an owned turn gets Library
    tools (`ChatTurnSetup.library_coedit`, from `owned_turn` and
    `LIBRARY_ENABLED` in `chat/process_message.py:prepare_chat_turn`).
    With the Library on and no sandbox tools (`chat/agent.py:ChatFeature`,
    `library_without_sandbox`), the system prompt says that the agent cannot
    save Library files and that memory notes are not Library files
    (`prompts/tool_prompts.py:LIBRARY_WITHOUT_TOOLS_GUIDANCE`), or, for a
    turn with the document tools, `LIBRARY_DOCUMENTS_ONLY_GUIDANCE`.
13. `expected-version` **Version writes from a person name the version they
    saw.** Restore and upload of a version take `expected_version`; a newer
    version gives the same CONFLICT for both, with `current_version`,
    `current` and `newest` (`db/library_files.py:stale_version_error`, from
    `restore_version` and `upload_version`). The web sends the newest version
    it shows.
14. `web-owner-only` **The web shows every action to the viewer.** Each
    item that loads is the viewer's own, so the row menu always has Rename,
    Move and Delete, and Ask Onyx for a file
    (`sections/library/useLibraryItemActions.tsx`). The
    server checks the owner again.
15. `live-update-no-view` **Only the open of the file page records a
    view.** A GET must not write
    (`tests/unit/onyx/server/test_route_contract.py` fails a GET that
    commits), so `GET /library/files/{id}` records nothing.
    `POST /library/files/{id}/view` records the view (Recent); `sections/library/LibraryFilePage.tsx` calls it once per open of a
    live file (`recordLibraryView`). A chat card, a tab, the sidebar and
    `lib/library/live/hooks.ts:useLibraryLiveFile` only read the file, so a
    new version adds no Recent entry.
16. `live-baseline` **The live page follows a baseline, not the file
    record.** The file record can reach a new version first (a focus
    revalidation, the person's own upload). The feed key and the event use
    the baseline in the hook's state, which moves only when versions arrive
    or the person navigates. A baseline taken from `file.newest_version`
    loses the notice. The baseline never moves down: a version that went
    away only makes the hook read the file record once.
17. `change-text-untrusted` **The text of a change comes from a file or an
    agent.** `purpose`, `label`, `before` and `after` render as plain text
    through `Text`, each in a `dir="auto"` block, never through `markdown()`.
18. `change-keys-untrusted` **The keys and anchors of a change come from the
    server.** `lib/library/live/highlight.ts:parseLinesKey` accepts only the
    exact form with numbers in range; only numbers go on to the viewer, and
    the viewer builds no HTML or selector from a key. At most 200 units
    (the server's `MAX_UNIT_CHANGES`) and 200 marked blocks.
19. `change-marks-layout` **The change marks must not move a block or a
    code block's state.** The labels and markers are elements, so they
    take the place of a block in the prose rules `> :first-child`,
    `h2 + *` (also `h3`, `h4`, `hr`) and `> :last-child`; the plug-in adds
    `mt-0` or `mb-0` to the block that lost its rule. A marked `pre` keeps
    its tag, and `AnswerCodeBlock` (`lib/answerText/codeBlocks.tsx`) keeps
    its classes and `data-library-change`: a new tag changes the React keys
    of each later code block, so Dismiss would mount them again.

---

## Decisions

- **Files stay `ChatArtifact` rows.** The Library adds placement columns to
  the published file table instead of a new file table, so chat cards,
  versions, serving and indexing keep one record.
- **Drives, not folders, hold the owner.** A folder has no owner column;
  the owner of its drive root owns everything under it.
- **No sharing.** An item belongs to its drive's owner; there are no
  grants, no Shared with me and no share notifications. The owner's chats
  and agents act as the owner. Co-editing is between the owner's chats.
- **404, never 403.** Another user gets the same NOT_FOUND as for an
  unknown ID, so a link does not tell that an item exists.

---

## Known issues

- **Transfer on user delete is missing.** A deleted user's drives go with
  them.
- **Library search finds names only.** The home's search box does not
  read file text; content search runs in chat (a miss links there).

---

## Dependencies

- [[file-store-and-user-files]]: the file rows, the save, blobs and indexing.
- [[access-control]]: the search ACL (the owner's email).
- [[background-jobs]]: the beat that indexes Library files.

---

## Recipes

- `add-library-route` **Add a Library route.** Copy
  `server/features/library/api.py:move_library_items`: check the owner with
  the `*_for_user` helper or `require_owned_item(s)`, write through a
  `db/library_folders.py` helper that locks in order ([[#lock-order]]),
  commit, then send index work. Add the test helper to
  `tests/integration/common_utils/managers/library.py`.
- `investigate-library-access` **Investigate a 404.**
  Find the item's `root_id` and the root's `owner_user_id`; only that user
  can reach the item. Check that the user is not anonymous or limited.
- `investigate-library-search` **Investigate a Library file that search does
  not find.** Read `chat_artifact.index_status` and `searchable`, and
  `searchable` of each folder in `ancestor_ids`. Then check that the
  document's ACL holds the owner's email.

---

## Verification

- `backend/tests/integration/tests/library/` covers the API, uploads,
  serving and user delete, and that another user gets 404 on every route;
  `backend/tests/integration/tests/library/conftest.py` gives each test a
  drive.
- `backend/tests/external_dependency_unit/db/` (the `test_library_*`
  modules) covers the owner check, locks, the delete, names and the save to the
  Library (`backend/tests/external_dependency_unit/db/test_library_save_to_library.py`);
  `backend/tests/external_dependency_unit/document_index/test_library_search.py`
  covers that only the owner finds a file.
- `backend/tests/external_dependency_unit/server/features/test_library_feed_api.py`
  covers the feed route through a FastAPI test client: the
  owner, another user's 404, a deleted file, the query bounds and that a poll records no view.
- `web/src/lib/library/live/` and `web/src/sections/library/` hold the Jest
  tests of the live file page (the feed hook, the notice, the change marks
  and the page with a mocked server). `web/tests/e2e/library/library_live.spec.ts`
  checks the live page and the marks in a real browser (scroll, layout,
  labels); it adds the change rows to the real feed answers, because no REST
  route writes one. The rows are in
  `web/tests/e2e/library/library_live_fixture.json`, and
  `backend/tests/unit/onyx/library/collab/formats/test_library_live_fixture.py`
  checks them against the Markdown format.
- `backend/tests/integration/tests/library/test_library_feed.py` covers the
  feed route on a deployment: two agent saves through the submit function
  (saved, then merged) and an upload.
- `web/tests/e2e/library/` covers the pages. Every spec there is
  `@exclusive`, so run it with `--project=exclusive`.
