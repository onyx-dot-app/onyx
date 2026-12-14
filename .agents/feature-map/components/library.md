# Library

> Each user's My Library: every file that their chats publish lives in a drive of folders, outlives the chat that made it, and is served by the `/library` routes. This component owns the drive tables, ownership and the shared-chat version rule, placement, move and permanent delete.

**Verified against:** `91bab55b12` (2026-12-08)
**Edition:** CE

---

## User experience

- **Every published file** appears in its chat owner's My Library, by default
  at the root. Files keep their versions. A file stays when its chat is
  deleted, by any delete path, the retention task included.
- **Uploads.** The owner uploads files (`POST /library/files`, the Upload
  tile, the header's Upload button or a drop on the page). An upload is always a new file
  (`source` UPLOAD, no chat, no path), named " (n)" on a clash. Later saves
  and restores add versions to it as to a file a chat made.
- **The owner** opens, renames, moves and restores versions of their files,
  makes folders, and turns Searchable off on a file or a folder. Searchable
  off takes the file, or every file below the folder, out of search.
- **Delete is permanent and owner only.** There is no Trash. The page and
  the file panel's menu ask in a dialog that says the delete cannot be
  undone, then `POST /library/delete` deletes the file, or the folder with
  every folder and file below it, at once. The agent's delete asks for
  approval every time (`onyx:artifacts.delete` always asks, with no Approve
  for this chat, and is refused in a scheduled run or a run without
  asking), and its card says that it cannot be undone (for a folder, how
  many files go with it, or that it is empty). The agent renames (EDIT) and deletes (OWNER)
  folders through the same functions (`artifact_operations._manage_folder`).
- **Agent references.** A bare Library file id given where the tools take a
  version file ID reads the newest version (`_published_file`). A publish
  that makes a new file while a checkout of the chat points at a VM path
  that is gone adds a hint to publish to the old file's url
  (`_add_moved_hints`); the old checkout row stays.
- **Agent writes that others can read ask first**
  (`artifact_operations.library_approval_details`, from the
  `library_grant` rows; none exist until sharing ships, so nothing asks
  yet). An agent move, or a new file published into a folder, that lets
  principals read it who could not before (`db/library.py:widened_access`;
  VM content is the user's only) asks with `onyx:library.widen`. Its card
  names the new readers ("Visible to 12 more people and Anyone at Acme")
  and keeps them under `_approved_readers`, a key the card does not show;
  the write rechecks them under its lock (`lock_folder_for_new_file`,
  `move_library_file__no_commit`, `move_library_folder__no_commit`) and
  refuses more. It always asks and is refused where nobody can answer (a
  scheduled run, a run without asking). A new version, `update` or
  `restore_version` of a file that others can read asks with
  `onyx:library.publish`, which a chat grant can cover and a scheduled run
  parks on. One card lists every write of a call and names the strictest
  action (widen, then publish, then delete), so an approved delete covers
  no shared write. `create_folder` never asks.
- **Shared chats.** A reader of a shared chat opens only the versions that
  chat wrote, only in files of the chat owner's drive, and nothing once the
  chat or the file is deleted. Library sharing is separate from chat
  sharing.
- **Any other user** gets the same 404 for an item as for a missing one.
- **User delete** purges the user's drive with its stored files.
- **The rail tab** shows when chats get sandbox tools
  (`UserSettings.chat_sandbox_available`), as do the chat starter tiles
  (Doc, Slides, Sheet); Upload always shows, and `/app/library` opens
  without it.
- **The Library sidebar** (`web/src/sections/library/LibrarySidebarContent.tsx`)
  shows My Library with a folder tree (open along the open folder's path;
  the folder icon toggles a folder) and the views of
  `web/src/lib/library/utils.ts`: Recent, From chats, Uploads, Documents,
  Sheets, Slides and Images. A view is `/app/library/views/<view>`, a list
  of `GET /library/recent` with `source` and `category`
  (`db/library.py:artifact_category_clause`, the agent list's types); the
  page's search stays in the view.
- **Versions are for power users.** A file opens in a new chat's panel with
  no versions panel: a file with more than one version has Version history in
  its menu, a dialog with Open, Restore and Compare.
- **A chat links a file with an `@` mention.** The composer's `@` menu
  (`web/src/sections/input/AppInputBar.tsx`,
  `web/src/lib/library/hooks.ts:useMentionableLibraryFiles`, the files the
  chat wrote first, from `/api/library/recent?chat_id=`) puts a file
  mention in the message (`backend/onyx/chat/mention_models.py:FileMention`);
  acceptance records the files the user can read
  (`backend/onyx/library/linked_files.py:mentionable_library_files`), and the
  model gets a `<library_file>` message (`backend/onyx/chat/models.py:mention_messages`).
  The chat stays linked to every file its branch mentioned
  (`linked_library_files`): each turn's first sandbox call copies the newest
  version into the working directory at the file's name, with a checkout, so a
  publish of the path adds a version
  (`backend/onyx/tools/tool_implementations/sandbox/file_copies.py:TurnFileCopies`,
  the Linked files rule). A changed copy stays: the daemon replaces a copy
  only while it still has its version's hash (`WriteFile.replace_sha256`,
  `microvm/internal/guestd/files/ops.go`), and another file at the name is
  never replaced. A message sent into the running response links its files
  at once (`backend/onyx/chat/agent.py` → `SandboxTurn.link` →
  `TurnFileCopies.offer_linked`). Edit in chat starts a new chat with the file
  mentioned.

## Scope

- Owns the drive: `library_folder`, the placement and provenance
  columns of `chat_artifact` and `chat_artifact_version`, the
  `library_checkout` rows (a chat's VM copy and the version it is based
  on), and the empty `library_grant`, `library_view` and
  `library_admin_action` tables, which later features fill.
- Owns the role rule (`has_library_role` with READ, EDIT or OWNER; today
  only the drive's owner has a role) with its SQL twin
  (`file_has_library_role`), and the version rule (`can_read_version`, in
  SQL `chat_version_readable`), which `/chat/file`, `/chat/artifacts/{id}`
  and the chat's published-files list apply. Each caller names the role it
  needs: READ to open, list and read, EDIT to change, OWNER to delete and
  set Searchable.
- Owns placement of new files, the adopt step that places rows old code
  inserted, and the delete.
- Owns the three-way line merge and the read-merge-save loop that commits
  an agent's copy of a file
  (`backend/onyx/library/commit.py:commit_version`).
- [[code-execution]] owns the publish tools and the agent write path;
  [[chat-persistence]] owns the save of a version (`save_chat_artifact`) and
  the chat delete; [[file-store-and-user-files]] owns the blobs and the file
  route; [[chat-frontend]] owns the Library page.
- Not yet built, planned for the sidebar: Shared with me (with Library
  sharing, `library_grant`), Chats with files (the chats that made the
  user's files), Pinned files (a pin flag) and storage use (with a quota).
  With Spaces, the sidebar's top lists My Library and each Space.

## Architecture

- **Ownership by root.** A drive's root has `owner_user_id`, and its id is
  `md5('library_root:' || user_id)::uuid` (`db/library.py:library_root_id`, and
  the migration in SQL). Every folder and placed file names its root, so
  ownership needs no join. `ChatArtifact.user_id` is the creator and gives no
  access.
- **Placement.** A publish at a new VM path locks its folder (the owner's
  root by default) FOR UPDATE, picks a free name, and inserts the placed row
  (`db/chat.py:save_chat_artifact`, `db/library.py:lock_folder_for_new_file`).
  A row left unplaced by old code is placed by its next publish or by
  `adopt_unplaced_files`, which the artifact indexing beat runs each tick.
  Adopt also deletes every versionless row, placed or not, with its search
  document: an old-code hard chat delete in a rolling deploy leaves one.
  A file of a soft-deleted chat, which old code hid, is placed as a normal
  PENDING file, by the migration and by adopt.
- **Locks.** Root, then folders, then files, then versions. Folder create,
  rename, move, Searchable and delete collection lock the root of the
  item's own drive FOR UPDATE first, not the root of the user who acts. A
  new file locks only its folder.
- **Folder paths.** A folder's `ancestor_ids` lists its ancestors, root
  first. A move rewrites the arrays of the subtree in one statement
  (`_rebase_descendants`); its slice needs an explicit upper bound, because
  an open `[n:]` slice compiles to `[n:NULL]`, which is NULL.
- **Listings** of a folder and the recent files are keyset pages
  (`next_cursor`). A folder page gives every folder before the first file.
- **Versions are permanent.** Only a whole-file delete
  (`db/library.py:delete_chat_artifact`) deletes a version, so a version
  number always names one text. An agent's checkout and the commit's
  compare-and-swap name versions by number; a reused number would merge
  against another text and lose a change. A failed publish deletes only the
  files that it created (`db/chat.py:delete_created_chat_artifacts`).
- **Commit models** (`backend/onyx/library/models.py`): the save target,
  `PublishedFile`, the save errors and the commit results (`Saved`,
  `Merged`, `Unchanged`, `Conflict`, `Stale`, `Refused`, each with the
  `write_back` text that the VM copy gets). The database and tool layers import them.
- **Delete** (`db/library.py:collect_library_delete_targets__no_commit`,
  then `delete_library_targets`) locks the root and collects the file ids
  (for a folder, every file below it), commits, then deletes each file
  through `delete_chat_artifact` (blobs, then rows) with no lock across the
  file store calls, and deletes the folders last when no file is left below
  them (the parent FK cascades). The caller removes the search documents.
  A file whose blob delete fails stays for a retry (503 on the route, a tool
  error for the agent). A save that races a delete finds no row and raises
  `ArtifactNotFound` (the publish's per-file `deleted` result); a republish
  at the VM path makes a new file.
- **Permission at save.** `save_chat_artifact` checks EDIT for the acting
  user (`writer_user_id`, else the writing chat's owner) under the file's
  row lock and raises `LibraryForbidden` (the publish's per-file
  `forbidden` result). A refused save deletes the blobs that it stored.
- **Search.** A file may have a document only when it is placed and
  searchable along with every folder above it
  (`db/library.py:file_is_searchable`). The document ACL is the drive owner's
  email.

## Contracts and traps

1. `root-id-is-md5` **The root id is computed, not stored per user.** Code
   and the migration both derive it with md5. Change both or neither.
2. `no-chat-import` **`db/library.py` must not import `db/chat.py`.** Shared
   low-level helpers (`newest_available_version`, `delete_chat_artifact`,
   `lock_chat_artifact_version_files`) live in `db/library.py`, and
   `db/chat.py` imports them.
3. `artifact-origins-first` **`user_can_access_chat_file` decides
   `CHAT_ARTIFACT` and thumbnail records before every other check.** A
   message that lists a Library file grants nothing; only ownership or the
   chat that wrote the version does.
4. `index-changes-after-commit` **Library writes return the index work.**
   `LibraryIndexChanges` lists the documents to delete and the files to send;
   the caller acts on it after its commit.
5. `nullable-placement` **`folder_id`, `root_id` and `name` stay nullable.**
   Old code inserts rows without them during a rollout; adopt places them.

## Dependencies

- [[chat-persistence]]: chats, the version save, and the chat that wrote a version.
- [[file-store-and-user-files]]: blobs of every version, thumbnail and preview.
- [[document-index]]: one document per file, removed on delete.
- [[background-jobs]]: the adopt step in the indexing beat.

## Verification

- `backend/tests/integration/tests/library/`: owner-only routes, chat delete,
  the version rule, permanent delete of a file and a folder subtree, user
  delete, the subtree paths after a folder move, and paged listings.
- `backend/tests/external_dependency_unit/opensearch/test_chat_artifact_search.py`:
  chat deletes keep documents; Searchable off and a delete remove them.
