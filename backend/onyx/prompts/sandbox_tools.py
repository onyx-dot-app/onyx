from onyx.file_store.constants import ARTIFACT_TEXT_MAX_FILE_BYTES
from onyx.prompts.tool_prompts import WHEN_TO_WRITE_A_DOCUMENT
from onyx.server.features.sandbox.exec_output import EXEC_CALL_OUTPUT_MAX_BYTES
from onyx.server.features.sandbox.harness_base import (
    AGENT_FILES_DIR,
    ARTIFACT_FILES_DIR,
    CHAT_FILES_DIR,
    ONYX_VM_FILES_ROOT,
    PROJECT_FILES_DIR,
    SEARCH_FILES_DIR,
    TOOL_FILES_DIR,
)
from onyx.tools.tool_implementations.sandbox.models import (
    ARTIFACT_TEXT_MAX_ITEMS,
    ARTIFACTS_MATERIALIZE_MAX_ITEMS,
    FIND_MAX_MATCHES,
    LIBRARY_SEARCH_MAX_QUERIES,
    MANAGE_LIBRARY_MAX_OPERATIONS,
    PUBLISH_FILES_MAX_BYTES,
    PUBLISH_FILES_MAX_FILES,
    READ_DEFAULT_LINES,
    READ_MAX_LINES,
)

CHAT_FILES_LAYOUT = (
    f"{CHAT_FILES_DIR}/ has copies of the chat's files: the user's uploads, "
    f"the project's files in {PROJECT_FILES_DIR}/ and the agent's files in "
    f"{AGENT_FILES_DIR}/. Each name starts with a short file ID. Onyx can "
    f"put back the original files at any turn, so changes in {CHAT_FILES_DIR}/ "
    f"can be lost. Files from search results are in {SEARCH_FILES_DIR}/. "
    f"Files that tools returned are in {TOOL_FILES_DIR}/; a file from the "
    "current turn can take a moment to appear."
)

# The system prompt's last section when the turn offers sandbox tools: facts
# about the VM, with the chat's working directory. It is the only part of the
# prompt and the tool definitions that names one chat, so it comes last.
ENVIRONMENT_SECTION = f"""
# Environment
- Machine: a private Linux VM for this chat. The shell is bash.
- Working directory: {{workdir}}
- Saved across turns: the files in the working directory, except dependency and cache folders such as node_modules and .venv.
- Lost when the VM stops after a while without use: running commands, installed packages and files outside the working directory.
- Python: has pandas, numpy, matplotlib, pillow, openpyxl, python-docx, python-pptx, pdfplumber and requests. Python variables end when the command that runs Python ends; files stay.
- Fonts: none for Chinese, Japanese or Korean. That text shows as boxes in rendered images, such as charts.
- Chat files: {CHAT_FILES_LAYOUT}
- Long tool results: the result shows part of the text and the path of a file in the VM that holds the text.
""".strip()

# The tools section's lines for the sandbox tools that the turn offers.
# `{edit_tools}` names the file tools; FILE_EDIT_SHELL_USE follows when the
# turn offers the command tool `{shell}`, then SHELL_SEPARATOR_GUIDANCE.
FILE_EDIT_GUIDANCE = "Change files with {edit_tools}."
FILE_EDIT_SHELL_USE = " Use {shell} for generated or bulk changes."
SHELL_SEPARATOR_GUIDANCE = 'Do not chain commands with `echo "===="` separators.'
# Follows SHELL_SEPARATOR_GUIDANCE. A model wrote a brief with printf, one line
# at a time; each line that starts with "-" failed, and the reply said that
# the file was complete.
SHELL_FILE_WRITE_GUIDANCE = (
    "If a step that writes a file fails, say so. Do not say that the file is "
    "complete until you checked it."
)
# Follows SHELL_FILE_WRITE_GUIDANCE. GPT-5.1 put a requested Python file in
# its reply and made no file.
CODE_FILE_GUIDANCE = (
    "When the user asks for a file of code, such as a script, a program or a "
    "config file, make the file: write it in the VM, run it with {shell} if it "
    "can run, and publish it with {publish} in the same turn. Do not only show the "
    "code in your reply: a file that is only in your reply or in the VM does "
    "not reach the user. To let the user open a VM file that they do not need "
    "to keep, link its path in your reply, such as [report.pdf](out/report.pdf): "
    "the link opens the file in the VM, and the chat keeps no copy."
)
# Follows CODE_FILE_GUIDANCE when the Library is on.
CODE_FILE_LIBRARY_GUIDANCE = (
    " A published file goes to the user's Library, so publish only files that "
    "the user should keep."
)
# Follows CODE_MODE_GUIDANCE when the turn offers the command tool `{shell}`:
# the Environment section describes the VM, which the code of a `{name}` program
# cannot reach by itself.
CODE_MODE_VM_GUIDANCE = (
    "Commands and Python packages of the VM in the Environment section are "
    "reached only through {shell}, and its files through {shell} or another tool "
    "that takes VM paths. The Python code of a `{name}` program itself cannot "
    "open, write or check files.\n"
)

# The command tool's description. `{start_rule}` is the shape's rule for
# another directory (EXEC_WORKDIR_RULE or EXEC_CD_RULE). The environment
# section gives the working directory's path, so tool definitions name no
# chat.
EXEC_COMMAND_DESCRIPTION = f"""Runs a command with bash, returning output or a session ID for ongoing interaction. Each call starts in your working directory; `cd` and environment changes do not carry over to the next call. {{start_rule}}

Usage:
- The command runs without a PTY: stdin, stdout and stderr are plain pipes.
- A command that is still running when the wait ends returns a session ID. It keeps running, also across turns, until it ends, reaches its time limit or the VM stops. Poll it with an empty {{write_stdin}} call and a long wait, or interrupt it.
- To write a text file, use a file tool or one quoted heredoc (`cat > notes.md <<'EOF'` ... `EOF`), not printf or echo for each line: printf reads a line that starts with `-` as an option.
- Each call keeps the first and last {EXEC_CALL_OUTPUT_MAX_BYTES // 2 // 1024} KB of the command's output. Output over the limit is cut in the middle, and the result gives the original character count. To read a long output, filter it with rg, head or tail, or redirect it to a file and read parts of the file."""
EXEC_WORKDIR_RULE = "Pass `workdir` when the command needs another directory."
EXEC_CD_RULE = "Start the command with `cd <dir> &&` when it needs another directory."
# A search result whose original file the chat's sandbox gets
# (tools/tool_implementations/sandbox/file_copies.py); the path is relative to
# the working directory, as the paths of chat files are.
SEARCH_FILE_GUIDANCE = (
    "Only a short excerpt from this document is shown below. The complete "
    'file is in the sandbox at "{filename}"; read or analyze it with shell '
    "commands. If the file is missing in the turn of this search, it may "
    "still be copying; try again shortly. In a later turn, search again to "
    "bring it back, or work from the excerpt.\n\n"
    "Excerpt: {content}"
)

ATTACHMENTS_NOT_SAVED_NOTE = (
    f"Onyx can put back the original files in {CHAT_FILES_DIR}/ at any turn. "
    f"Write the changed file to a path outside {CHAT_FILES_DIR}/ to keep it."
)

WRITE_STDIN_DESCRIPTION = """Writes characters to the stdin of a command that {shell} started and returns recent output. Empty chars poll for new output; "\\u0003" interrupts the command.

Usage:
- Poll a running command with empty chars and a long wait.
- Interrupt commands that you no longer need with "\\u0003".
- A session ID stops working when its command ends or the VM stops.
- Output has the same limits as {shell}."""

# Code mode keeps at most 2,000 characters of a tool description
# (code_mode/stubs.py MAX_TOOL_DESCRIPTION_CHARS); this one fits whole.
APPLY_PATCH_DESCRIPTION = """Edit files with a patch in this format, a stripped-down, file-oriented diff:

*** Begin Patch
[ one or more file sections ]
*** End Patch

Each file section starts with one of three headers:

*** Add File: <path> - create a new file. Every following line is a + line (the initial contents).
*** Delete File: <path> - remove an existing file. Nothing follows.
*** Update File: <path> - patch an existing file in place, optionally followed by *** Move to: <new path> to rename it.

An update has one or more hunks, each introduced by @@ (optionally followed by a header such as a class or function line). Within a hunk each line starts with " " (context), "-" (removed) or "+" (added).

Grammar:
Patch := Begin {{ FileOp }} End
Begin := "*** Begin Patch" NEWLINE
End := "*** End Patch" NEWLINE
FileOp := AddFile | DeleteFile | UpdateFile
AddFile := "*** Add File: " path NEWLINE {{ "+" line NEWLINE }}
DeleteFile := "*** Delete File: " path NEWLINE
UpdateFile := "*** Update File: " path NEWLINE [ "*** Move to: " newPath NEWLINE ] {{ Hunk }}
Hunk := "@@" [ header ] NEWLINE {{ (" " | "-" | "+") text NEWLINE }} [ "*** End of File" NEWLINE ]

Rules:
- Include a header with the intended action (Add/Delete/Update).
- Prefix new lines with + even when creating a file.
- Show 3 lines of context above and below each change. If that is not unique in the file, add @@ lines with the enclosing class or function.
- Paths are relative to the chat session directory, or absolute inside it. To change files elsewhere, use {shell}.
- The user sees the change as a diff. A successful call means the change is applied; a failed one returns an error.

Example:

*** Begin Patch
*** Add File: hello.txt
+Hello world
*** Update File: src/app.py
*** Move to: src/main.py
@@ def greet():
-    print("Hi")
+    print("Hello, world!")
     return None
*** Delete File: obsolete.txt
*** End Patch
"""

EDIT_DESCRIPTION = """Performs exact string replacements in files.

Usage:
- `old_string` must match the file exactly, including indentation. View the file with {shell} first, and copy the text without any line numbers.
- The edit will FAIL if `old_string` is not unique in the file. Either provide a larger string with more surrounding context to make it unique or use `replace_all` to change every instance of `old_string`.
- Use `replace_all` for replacing and renaming strings across the file. This parameter is useful if you want to rename a variable for instance.
- An empty `old_string` creates a new file with `new_string` as its contents. It fails when the file exists and is not empty.
- Paths are relative to the chat session directory, or absolute inside it. To change files elsewhere, use {shell}.
- The user sees the change as a diff. A successful call means the change is applied; a failed one returns an error.
"""

WRITE_DESCRIPTION = """Writes a file, overwriting the existing file if there is one at the path.

Usage:
- Prefer {edit} for changes to an existing file: it sends only the changed text.
- Missing parent directories are created. An existing file keeps its permissions.
- Paths are relative to the chat session directory, or absolute inside it. To change files elsewhere, use {shell}.
- The user sees the change as a diff. A successful call means the change is applied; a failed one returns an error.
"""

# library_write takes a text document that the model writes, and the chat
# shows it while the model writes it. The publish tools of both families give it.
_WRITTEN_TEXT_RULE = "- A document that you write yourself, such as a report, notes, a plan, a CSV or a markdown page, is never published here: write it with {library_write}, outside code, so the user sees it while you write it. Publish here only the files that a command or program made, such as a Word, PowerPoint, Excel or PDF file, a chart or an image."
# Where a file is: the VM (scratch) or the user's Library. Only a tool call
# keeps a file. The publish and document tools of both families give it.
_FILE_STATES = "- A file that you publish, or a document that you write with {library_write}, goes to the top of the user's My files in the Library, with its versions: the user sees and downloads it in this chat, other chats and search find it, and it stays when the chat is deleted. Any other file of yours is scratch in the VM: the user can open it from a link in your reply, such as [chart.png](outputs/chart.png), but the chat does not keep it."
# A tool call keeps a file, so a new document goes to the Library. The
# document tools of both families give it.
_DOCUMENT_STATE = "- A new document goes to the top of the user's My files in the Library, with its versions, and shows in this chat. Other chats and search find it, and it stays when the chat is deleted. A rewrite keeps the document where it is."
# The urls that a tool takes as a file's ID.
_FILE_URLS = "(an artifact url or the url of its Library page)"
_URL_AS_FILE_ID = (
    "A url of a file that the user gives {file_urls} also works as `file_id`."
)


LIBRARY_CREATE_LIBRARY_FILE_DESCRIPTION = f"""Publishes files from the VM to {{create_target}}: this is how a file you made reaches the user. Each file shows as a download card in your reply.

Usage:
- Write the file in the VM first, for example with {{shell}}. Memory notes are not files in the VM.
- Make and check files anywhere in the VM. Publish only finished deliverables, not drafts or intermediate files. A script that the user asks for is a deliverable. When the user asks for a file, or to turn something into a file or an artifact, publish it in the same turn: a file that is only in the VM does not reach the user.
{{written_text_rule}}- Before you publish a file that a command or program made, check its content, for example with `wc -l` and `head`. The result gives each file's `size_bytes`, and `line_count` for a text file: compare them with what you wrote.
- `file` is one file, with an optional `title`; `files` is up to {PUBLISH_FILES_MAX_FILES} files instead. Each must be a regular file of at most {PUBLISH_FILES_MAX_BYTES >> 20} MiB, in the working directory or under {ONYX_VM_FILES_ROOT}. Copy a file from elsewhere into the working directory first.
- If one file fails, the call publishes no new file. New versions of files that were published before can stay: the error names them.
- Publishing the same path again adds a new version of that file; earlier cards keep their version. To add a version to {{create_other_file}}, use {{replace}}.
{{publish_save_rule}}- Do not paste the contents of a published file into your reply.
- Do not tell the user that a file is available unless {{this}} succeeded or its error names the saved version.
- The files of this chat{{and_user_library_files}} can be found with {{list}} and copied into the VM with {{materialize}}.
"""

LIBRARY_WRITE_DESCRIPTION = f"""Creates or rewrites a document for the user: a Markdown, text, CSV, HTML, SVG or JSON document that you write yourself. It needs no VM and no code. The user sees the document beside the chat while you write it, and it is saved in the user's Library with its versions.

Usage:
- Use {{this}}, not your reply, {WHEN_TO_WRITE_A_DOCUMENT}
- Never write such a document from code and publish it: use {{this}}. Make Word, PowerPoint, Excel and PDF files, charts and images with a program in the VM instead.
- Not for code: write a script, a program or a config file in the VM, run it there if it can run, and publish it. To give the user a file that is in the VM already, publish it; do not write it again here.
- New document: give `title`, such as Launch Plan, `type` (markdown, the default, text, csv, html, svg or json) and the whole text as `content`. If this chat has a document with that title, nothing changes, and the error gives its library_file_id.
- Rewrite of a document: give `file` (its library_file_id or url) and the whole new text as `content`. `purpose` says why you make the change, in a short sentence. Read the document in this chat first. The new text replaces the version that this chat read or wrote last; changes that the user or other chats saved after it are merged with yours.
- To change a part of a document, or to add text at its end, use {{library_edit}}: you send only the change.
- The result gives the library_file_id and the version. Do not paste the document into your reply.
{_DOCUMENT_STATE}
"""


# The code mode group line of the Library tools, in the user's words. At most
# MAX_NAMESPACE_DESCRIPTION_CHARS (code_mode/prompt.py).
LIBRARY_NAMESPACE_DESCRIPTION = (
    "Files: the files of this chat and the user's Library. Publish, find, "
    "search, copy, change and save to the Library files and documents "
    "(Markdown, docx, xlsx, pptx, PDF) here."
)
LIBRARY_NAMESPACE_DESCRIPTION_WITHOUT_LIBRARY = (
    "Files: the files of this chat. Publish, find, copy and change files and "
    "documents (Markdown, docx, xlsx, pptx, PDF) here."
)

LIBRARY_LIST_DESCRIPTION = """{list_summary} By default, the files with the latest change (publish or rename) come first.

Usage:
- `sort` orders by first publish (created_at), latest change, a publish or rename (modified_at), file name or size; `sort_order` is asc or desc.
- `filters` keeps files by first publish, by latest change (publish or rename), by extension, or by category. {list_chat_id}{list_search}
- Each entry has the file's `library_file_id`, which stays the same across versions, and the `file_id` of its newest version. A file of the user's chats also has its path relative to its chat's working directory, and its chat. A version_number over 1 means that older versions exist.
- When more files exist, the result has a `next_cursor`. Send it with the same other arguments to get the next page.
"""

LIBRARY_SEARCH_DESCRIPTION = f"""Searches the files in the user's Library (My files), by content, name and title. Gives the best matches first, with snippets of the matching text. A file that is only in a chat is not in the Library and is not searched: list the files of this chat instead.

Usage:
- `search_query` takes 1 to {LIBRARY_SEARCH_MAX_QUERIES} queries; a file that matches more of them ranks higher. A query matches the content by words and meaning, and also matches a file whose name, title or chat title (of the user's chats) has every word of the query. `search_title_only` matches only the names and titles.
- Only the newest version of each file is searched. A file or version published in the last minute may not be searchable by content yet; it still matches by name and title, and its result has `content_indexed` false. Its content matches and snippets can then come from its previous version.
- `filters` keeps files by first publish, by latest change (publish or rename), by extension or by category. `chat_id` keeps the files of one chat. `scope.file_refs` searches only the files it names.
- With `sort` relevance (the default), content matches by meaning too, so the last results can be only loosely related. The other sorts match content by its words only and order the best matches: by first publish (created_at), latest change, a publish or rename (modified_at), name or size.
- A snippet has no line number. To find it in the file, find a phrase from the snippet in that file. `result_format` "metadata_only" leaves out the snippets.
- When more results exist, the result has a `next_cursor`. Send it with the same other arguments to get the next page.
- When the result has `content_search` "unavailable", this deployment matches names and titles only.
"""


# The user and other chats can change a file at the same time, and a save
# from a copy merges. The save tools of both families give it.
def _merge_results(after: str) -> str:
    return f"""- {after}, the result says what happened. With no note, your version was saved as it is.
- "this version has them and yours": other changes were merged with yours, and your copy now holds the new version. Read the copy again before your next change.
- A conflict saves nothing. Your copy now holds the newest text with your other changes. Make your change again at each conflict, then save again.
- "could not be updated" or "copy the file again": copy the file again, make your change again in the new copy, then save it."""


LIBRARY_PREPARE_MATERIALIZE_DESCRIPTION = f"""Copies files of this chat{{and_library_files_clause}} into this chat's working directory. The call ends when the copies are done, and gives each item's path and status.

Usage:
- Each item takes a `file_id` (that version) or a `library_file_id` (its newest version), from {{list}} or a {{create}} result. {_URL_AS_FILE_ID}
- By default, a copy goes to {ARTIFACT_FILES_DIR}/<short file ID>-<name>. `destination.directory`, an item's `relative_directory` and `file_name` choose another place and name in the working directory, outside {CHAT_FILES_DIR}/ or in {ARTIFACT_FILES_DIR}/.
- `destination.conflict_policy` applies to every copy except one to the default {ARTIFACT_FILES_DIR}/<short file ID>-<name>. It decides what happens when a file is already there: dedupe (the default) adds " (N)" to the name, overwrite replaces it, error fails the item. A copy to the default {ARTIFACT_FILES_DIR}/<short file ID>-<name> always writes the file again.
- One call copies at most {ARTIFACTS_MATERIALIZE_MAX_ITEMS} files. A failed item does not stop the others.
- To change a file: copy it to a directory outside {CHAT_FILES_DIR}/, change the copy, then save the copy as a new version with {{replace}}. Each copy records the version that it holds, so the replace merges the changes that the user or other chats saved after your copy.
{{edit_without_copy}}"""

LIBRARY_REPLACE_LIBRARY_FILE_DESCRIPTION = f"""Adds a version to a file of this chat{{or_library_file}}, from a file in the VM. The file keeps its name, type and place; earlier versions stay. The user and other chats can change the file at the same time: the replace merges their changes with yours.

Usage:
- `library_file_id` is from {{list}}, a {{create}} result or a {{materialize}} result. `file` is the new content, at most {PUBLISH_FILES_MAX_BYTES >> 20} MiB, in the working directory or under {ONYX_VM_FILES_ROOT}, with the file's extension. For a file of another type, publish a new file instead.
- First copy the file with {{materialize}}, then change the copy, then replace from the copy. The copy records its version, so you do not give `expected_current_version`. For a file that you did not copy, give the version that you read as `expected_current_version`.
{_merge_results("After a replace")}
{{edit_without_copy}}- The user sees a download card for the new version. `title` defaults to the current version's title. `version_reason` is a short note on why the version exists.
"""

LIBRARY_EDIT_DESCRIPTION = f"""Changes a part of a Markdown (.md) or plain text (.txt) document of this chat or of the user's Library, with no VM: you send only the changed text, and the result is a new version. The user and other chats can change the document at the same time: the changes that they saved after your version are merged with your edits.

Usage:
- `file` is the document's library_file_id or a url of it {_FILE_URLS}.
- The edits apply to the version that this chat read or wrote last. If this chat did not read the document yet, they apply to its newest version: read it first, so that you quote its text exactly.
- Each edit replaces `old_text` with `new_text`. `old_text` must be in that version one time: copy it exactly, without line numbers, and add text around the change to make it unique. All edits are saved, or none.
- An edit with no `old_text` adds `new_text` at the end of the document, on a new line, for example a new section.
- `purpose` says why you make the change, in a short sentence. The version history shows it.
- The result gives the new version. A note says when other changes were merged into it: read the new version before your next change.
- A conflict, or changes that cannot be merged, save nothing: read the document again, then make your edits again.
- To rewrite most of a document, use {{library_write}} with the whole new text. For a Word, PowerPoint, Excel or PDF file, copy the file into the sandbox, change the copy, and save it as a new version.
"""

LIBRARY_MANAGE_LIBRARY_DESCRIPTION = f"""Renames and deletes the files of this chat{{and_of_library}}, restores older versions, {{manage_summary_end}}.

Usage:
- `operations` runs up to {MANAGE_LIBRARY_MAX_OPERATIONS} operations in order. Each gives one result; a failed operation does not stop the others.
- rename: `{{{{"operation": "rename", "target": {{{{"library_file_id": ...}}}}, "new_name": "summary.md"}}}}`. `target` takes a `library_file_id` or the `file_id` of any version. The new name is a file name, not a path, with the current extension. Every version and later publishes of the same path keep it.
- restore_version: `{{{{"operation": "restore_version", "library_file_id": ..., "version_number": 2}}}}` adds a copy of that version as the newest version, with its title. Earlier versions stay.
- update: `{{{{"operation": "update", "library_file_id": ..., "file_uri": {{{{"file_id": ...}}}}}}}}` adds a copy of a version of any published file of the user, of the same type, as the file's newest version. `file_id` takes a file ID or a url. To rename the file too, add a rename operation.
- delete: `{{{{"operation": "delete", "target": {{{{"library_file_id": ...}}}}}}}}` deletes the file with all its versions for good; it cannot be restored. `target` takes a `library_file_id` or the `file_id` of any version.
{{manage_save}}- Deleting asks the user, and the whole call waits for the answer. Put deletes in their own call.
- The user and other chats can change a file at the same time. A restore or an update merges the changes that they saved during the call. Its result then has a `note`, which also says when no new version was saved: read the file before your next change.
"""

# The parts of the sandbox tool descriptions that change with the Library
# (LIBRARY_ENABLED): each name gives the text with the Library, then the text
# without it. SandboxTool.describe_in fills them; a part can name the tools as
# a description does. A line part ends with its newline.
LIBRARY_DESCRIPTION_PARTS: dict[str, tuple[str, str]] = {
    "file_urls": (_FILE_URLS, "(an artifact url)"),
    "create_target": ("the user's Library", "the user"),
    "create_other_file": ("a file of the user's Library", "another file of this chat"),
    "and_user_library_files": (" and the user's Library files", ""),
    "and_library_files": (" and the files in the user's Library", ""),
    "and_library_files_clause": (", and files in the user's Library,", ""),
    "and_of_library_files_clause": (", and of files in the user's Library,", ""),
    "and_in_library_files": (" and in files in the user's Library", ""),
    "and_of_library": (" and of the user's Library", ""),
    "or_library_file": (" or a file in the user's Library", ""),
    "also_library_file": (", also a file in the user's Library", ""),
    "also_library_page": (", also the url of a Library page", ""),
    "list_summary": (
        "Lists the user's files: the files of this chat and the files in the user's Library (My files). Each entry is the newest version of a file, and `in_library` says whether it is in the Library; a file of this chat that is not in the Library is not listed in other chats.",
        "Lists the files of this chat. Each entry is the newest version of a file.",
    ),
    "list_chat_id": (
        "`chat_id` lists the files of one chat of the user: of another chat, only those in the Library.",
        "The files of another chat are not listed, also with `chat_id`.",
    ),
    "version_urls": (
        "/v<N> at the end of an artifact url, or ?version=N on a Library page url,",
        "/v<N> at the end of the url",
    ),
    "list_in_library": ("; `in_library` says which are in the Library", ""),
    "written_text_rule": (_WRITTEN_TEXT_RULE + "\n", ""),
    "file_states": (_FILE_STATES + "\n", ""),
    "publish_save_rule": (
        _FILE_STATES + "\n",
        "",
    ),
    "edit_without_copy": (
        "- For a small change to a Markdown or text file, {library_edit} needs no copy.\n",
        "",
    ),
    "edit_after_read": (
        "- To change a Markdown or text file after you read it, give {library_edit} the version that you read.\n",
        "",
    ),
    "list_search": (
        " To find Library files by their content, name or title, search them instead.",
        "",
    ),
    "manage_summary_end": (
        "adds stored files as new versions, and saves files of this chat to the user's Library",
        "and adds stored files as new versions",
    ),
    "manage_save": (
        '- save_to_library: `{{"operation": "save_to_library", "target": {{"library_file_id": ...}}}}` moves a file of this chat into the user\'s Library, with all its versions, at the top of My files or into the folder `folder_id`. Then other chats and search find it, and it stays when the chat is deleted. Use it only when the user asks you to save or keep a file in their Library; never save on your own. A file that is in the Library already stays where it is.\n',
        "",
    ),
    "artifact_actions": (
        "Publish, replace, list, search, read, find in, rename, restore, delete and save to the Library",
        "Publish, replace, list, read, find in, rename, restore and delete",
    ),
    "list_query": (
        " With `query`, list searches the content, names and titles of the Library files only and gives the best matches first, with snippets of the matching text. A result with `content_indexed` false is not searchable by content yet, usually for a minute after its publish: it matches by name and title, and its content matches and snippets can come from its previous version.",
        "",
    ),
    "artifact_save": (
        "- save_to_library: moves the file at `url`, a file of this chat, into the user's Library with all its versions, at the top of My files or into the folder `folder_id`. Then other chats and search find it, and it stays when the chat is deleted. Use it only when the user asks you to save or keep a file in their Library; never save on your own.\n",
        "",
    ),
}

_TEXT_SCOPE = f"""- The text is extracted on the server, without starting the VM: PDF pages, slides and spreadsheet sheets (one page per sheet), Word, HTML, text and other document formats. Images have no text. A file larger than {ARTIFACT_TEXT_MAX_FILE_BYTES >> 20} MiB is not read here; copy it into the VM instead.
- One call takes up to {ARTIFACT_TEXT_MAX_ITEMS} files. If any file is refused, the call fails with every reason."""

LIBRARY_READ_DESCRIPTION = f"""Reads the text of files of this chat{{and_of_library_files_clause}} by numbered lines or by pages.

Usage:
- Each item takes a `file_id` (that version) or a `library_file_id` (its newest version, or `version_number`). {_URL_AS_FILE_ID} Each result gives the version read and the file's latest_version_number.
- mode lines (the default) reads `max_lines` lines ({READ_DEFAULT_LINES} by default, at most {READ_MAX_LINES}) from `start_line`. mode pages reads pages `start_page` to `end_page` of a PDF, slide deck or spreadsheet. Page breaks show as `--- page N ---` lines.
- A long result stops early: read again with `start_line` set to its `next_start_line`. In mode pages, keep the same pages; the read goes on to their end, and `next_start_line` is null once their last line shows. A very long line is cut.
{{edit_after_read}}{_TEXT_SCOPE}
"""

LIBRARY_FIND_DESCRIPTION = f"""Finds the lines that contain a text or a regular expression in files of this chat{{and_in_library_files}}, like grep. Each match gives its line number and page; read the file from that line for more.

Usage:
- Each item takes a `file_id` (that version) or a `library_file_id` (its newest version, or `version_number`), and a `pattern`. {_URL_AS_FILE_ID}
- The pattern is literal text by default, in any case; `regex` makes it a regular expression and `case_sensitive` matches case. A pattern matches within one line.
- `start_line`/`end_line` or `start_page`/`end_page` limit the search. `context_before_lines` and `context_after_lines` show nearby lines.
- At most `max_matches` matches come back (at most {FIND_MAX_MATCHES}); `next_match_offset` gives the next ones as `match_offset`, with the same `start_line`. A search that takes too long stops with timed_out and `reached_line`, and it can stop after matches that did not fit: page through them with `next_match_offset` first. When `next_match_offset` is null, search the rest with `start_line` set to `reached_line` and `match_offset` 0.
{_TEXT_SCOPE}
"""

# The artifact tool (sandbox_tools.ArtifactTool). The code mode program search
# matches its first sentence.
ARTIFACT_DESCRIPTION = f"""{{artifact_actions}} the files of this chat (artifacts){{and_library_files}}. A published file shows as a download card in your reply, and its url opens it for the user.

Actions:
- publish (the default): gives `file_path`, or up to {PUBLISH_FILES_MAX_FILES} `file_paths`, from the VM to the user in this chat. If one fails, no new file is published, but new versions of files that were published before can stay: the error names them. Each file is at most {PUBLISH_FILES_MAX_BYTES >> 20} MiB, in the working directory or under {ONYX_VM_FILES_ROOT}. Publishing the same path again adds a new version. Publish only finished deliverables, and do not paste their contents into your reply. When the user asks for a file, or to turn something into a file or an artifact, publish it in the same turn: a file that is only in the VM does not reach the user.
{{written_text_rule}}{{file_states}}- publish with `url` and `file_path`: adds a version to that file{{also_library_file}}. It keeps its name and type, so `file_path` needs its extension. First copy the file with read and `out_dir`, change the copy, then publish the copy with the url from your last result. The user and other chats can change the file at the same time: the publish merges their changes with yours. `force` replaces the newest version with no merge, so the changes saved after your copy are not in it; use force only when the user asks for it. `label` is a short note on why the version exists.
{_merge_results("After a publish with `url`")}
- publish with `url` and `path`: adds a copy of the published file that `path` names (a file ID or a url), of the same type, as the url's newest version. The url must name the newest version.
- list: the files of this chat{{and_library_files}}, newest first{{list_in_library}}. `type` keeps one type (image, sheet, slides, report, other); `after` takes the `next_cursor` of the previous page.{{list_query}}
- read: shows the text of files as numbered lines, without starting the VM. Name them with `url` (a url from an earlier result, or a url that the user gives{{also_library_page}}; {{version_urls}} names that version), or with `path` or `paths`, each a url or a file ID, up to {ARTIFACT_TEXT_MAX_ITEMS} files. `offset` is the first line and `limit` the most lines ({READ_DEFAULT_LINES} by default); a long result gives `next_start_line`. `offset` takes one file: page one file at a time. Images and files over {ARTIFACT_TEXT_MAX_FILE_BYTES >> 20} MiB have no text here.
- read with `query`: finds the lines that contain the text, in any case, with their line and page numbers; `limit` caps the matches and `offset` skips matches (`next_match_offset`).
- read with `out_dir`: copies up to {ARTIFACTS_MATERIALIZE_MAX_ITEMS} files into `out_dir`, in the working directory, outside {CHAT_FILES_DIR}/ or in {ARTIFACT_FILES_DIR}/, to work with them in the VM. Each copy records its version, so a publish of the copy with its url merges the changes that the user or other chats saved after the copy.
{{edit_without_copy}}- rename: gives the file at `url` the file name `name`, not a path, with the current extension. Every version and later publishes keep it.
- restore: adds a copy of the version at `url`, which ends in /v<N>, as the newest version. Earlier versions stay.
- delete: deletes the file at `url` (any of its urls) with all its versions for good, after the user approves; it cannot be restored.
{{artifact_save}}- A url is a link the user can open; give it to the user to point at a file.
"""
ARTIFACT_RESULTS = (
    "publish: {files: [{library_file_id, file_id, version_number, file_name, "
    "title, path, url, size_bytes, line_count}]}. list: {files: [{library_file_id, file_id, "
    "version_number, file_name, title, artifact_type, mime_type, "
    "file_size_bytes, created_at, modified_at, chat_id, chat_title, path, url, "
    "in_library}], "
    "next_cursor}. list with query: {results: [{file: {the list entry keys}, "
    "score, content_indexed, snippets}], next_cursor, complete}. read: "
    "{items: [{file: {...the list entry, "
    "latest_version_number}, total_lines, total_pages, start_line, end_line, "
    "text, next_start_line, truncated}]}. read with query: {items: [{file, "
    "total_matches_seen, matches: [{line, page, text, before, after}], "
    "next_match_offset, timed_out, reached_line, truncated}]}. read with "
    "out_dir: {items: [{library_file_id, file_id, version_number, file_name, "
    "path, file_size_bytes, mime_type, url, status, error}]}. rename, restore, "
    "save_to_library and publish with path: {results: [{operation, ok, "
    "library_file_id, file_id, version_number, file_name, url, version_reason, "
    "note}]}. delete: "
    "{results: [{operation, ok, library_file_id, file_name}]}."
)
