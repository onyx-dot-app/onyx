# Library

> Each user's My Library: every file that their chats publish lives in a drive of folders with a trash, outlives the chat that made it, and is served by the `/library` routes. This component owns the drive tables, ownership and the shared-chat version rule, placement, move, trash, restore and purge.

**Verified against:** `91bab55b12` (2026-12-08)
**Edition:** CE

---

## User experience

- **Every published file** appears in its chat owner's My Library, by default
  at the root. Files keep their versions. A file stays when its chat is
  deleted, by any delete path, the retention task included.
- **Uploads.** The owner uploads files (`POST /library/files`, the Upload
  tile, the toolbar or a drop on the page). An upload is always a new file
  (`source` UPLOAD, no chat, no path), named " (n)" on a clash. Nothing adds
  a version to it: `save_chat_artifact` refuses an `ArtifactById` save, and
  the publish tool tells the agent to save a new file.
- **The owner** opens, renames, moves and restores versions of their files,
  makes folders, and turns Searchable off on a file or a folder. Searchable
  off takes the file, or every file below the folder, out of search.
- **Trash.** A trashed item and everything below it leave the drive, search
  and every reader. Restore brings it back, with what went with it; an item
  that went with a folder can come back alone. A name a live sibling took
  gets " (n)" (the response names the final name), and an item whose folder
  is still in the Trash comes back to the root. A trashed folder's page lists
  nothing and offers Restore. Items trashed more than 30 days ago are purged daily, and "Delete
  forever" purges at once.
- **Shared chats.** A reader of a shared chat opens only the versions that
  chat wrote, never a trashed file, and nothing once the chat is deleted.
- **Any other user** gets the same 404 for an item as for a missing one.
- **User delete** purges the user's drive with its stored files.
- **The rail tab** shows when chats get sandbox tools
  (`UserSettings.chat_sandbox_available`), as do the chat starter tiles
  (Doc, Slides, Sheet); Upload always shows, and `/app/library` opens
  without it.
- **Versions are for power users.** A file opens in a new chat's panel with
  no versions panel: a file with more than one version has Version history in
  its menu, a dialog with Open, Restore and Compare.

## Scope

- Owns the drive: `library_folder`, the placement, trash and provenance
  columns of `chat_artifact` and `chat_artifact_version`, the
  `library_checkout` rows (a chat's VM copy and the version it is based
  on), and the empty `library_grant`, `library_view` and
  `library_admin_action` tables, which later features fill.
- Owns ownership (`owns_library_item`) and the version rule
  (`can_read_version`), which `/chat/file`, `/chat/artifacts/{id}` and the
  chat's published-files list apply.
- Owns placement of new files, the adopt step that places rows old code
  inserted, and the trash, restore and purge lifecycle.
- Owns the three-way line merge and the read-merge-save loop that commits
  an agent's copy of a file
  (`backend/onyx/library/commit.py:commit_version`).
- [[code-execution]] owns the publish tools and the agent write path;
  [[chat-persistence]] owns the save of a version (`save_chat_artifact`) and
  the chat delete; [[file-store-and-user-files]] owns the blobs and the file
  route; [[chat-frontend]] owns the Library page.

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
  A file of a soft-deleted chat, which old code hid, is placed already in
  the Trash, by the migration and by adopt.
- **Locks.** Root, then folders, then files, then versions. Folder create,
  rename, move, Searchable, trash, restore and purge collection lock the
  root FOR UPDATE first. A new file locks only its folder.
- **Folder paths.** A folder's `ancestor_ids` lists its ancestors, root
  first. A move rewrites the arrays of the subtree in one statement
  (`_rebase_descendants`); its slice needs an explicit upper bound, because
  an open `[n:]` slice compiles to `[n:NULL]`, which is NULL.
- **Listings** of a folder, the Trash and the recent files are keyset pages
  (`next_cursor`). A folder page and a Trash page give every folder before
  the first file.
- **Versions are permanent.** Only a whole-file purge
  (`db/library.py:delete_chat_artifact`) deletes a version, so a version
  number always names one text. An agent's checkout and the commit's
  compare-and-swap name versions by number; a reused number would merge
  against another text and lose a change. A failed publish deletes only the
  files that it created (`db/chat.py:delete_created_chat_artifacts`).
- **Commit models** (`backend/onyx/library/models.py`): the save target,
  `PublishedFile`, the save errors and the commit results (`Saved`,
  `Merged`, `Unchanged`, `Conflict`, `Stale`, each with the `write_back`
  text that the VM copy gets). The database and tool layers import them.
- **Trash** sets `trashed_at` and `trash_root_id` on the item's subtree,
  clears the files' VM path (so a republish at that path makes a new file)
  and marks them REMOVED. Purge deletes each file through
  `delete_chat_artifact(only_if_trashed=True)`, so a concurrent restore wins,
  then deletes the emptied folders.
- **Search.** A file may have a document only when it is placed, not trashed,
  and searchable along with every folder above it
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
- [[document-index]]: one document per file, removed on trash and purge.
- [[background-jobs]]: the adopt step in the indexing beat and the daily purge.

## Verification

- `backend/tests/integration/tests/library/`: owner-only routes, chat delete,
  the version rule, trash, restore, purge, user delete, the subtree paths
  after a folder move and restore, and paged listings.
- `backend/tests/integration/tests/migrations/test_library_migration.py`: the
  backfill, files of deleted chats in the Trash, the clashes that adopt
  places, and the downgrade.
- `backend/tests/external_dependency_unit/opensearch/test_chat_artifact_search.py`:
  chat deletes keep documents; trash and Searchable off remove them.
