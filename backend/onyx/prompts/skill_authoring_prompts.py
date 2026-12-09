# The descriptions of the skill authoring tools
# (tools/tool_implementations/skills/authoring_tools.py). The file tools keep
# the wording of the sandbox file tools (prompts/sandbox_tools.py), which
# their models are trained on, with the skill library in place of the
# session directory. `{files}`, `{edit}` and `{change}` name other tools.
# Code mode keeps at most 2,000 characters of a description.

SKILL_LIBRARY_RULES = """Skills:
- A skill is a folder: `<skill>/SKILL.md` and optional files such as `<skill>/scripts/run.py` or `<skill>/references/guide.md`. Paths are `<skill folder>/<file>`, never absolute.
- SKILL.md starts with YAML frontmatter: `name` (the folder name: lowercase letters, numbers and single hyphens) and `description` (what the skill does and when to use it). The instructions in Markdown follow.
- Write `<new-skill>/SKILL.md` to create a skill. You can change only the skills that {files} lists.
- Each call saves a new version of each skill it changes. A new skill is private to the user and turned on in their chats.
- A skill's name cannot change, and its SKILL.md cannot be deleted."""

SKILL_FILES_DESCRIPTION = """Lists and reads the skills in the user's skill library that you can create and change.

Usage:
- No path: list the skills you can edit, with their folders.
- A skill folder, such as `my-skill`: list its files.
- A file, such as `my-skill/SKILL.md`: read its text. Continue a long file with `offset`.
- Read a file before you change it with {change}."""

SKILL_FILES_PATH_DESCRIPTION = (
    "Empty to list the skills you can edit; a skill folder to list its files; "
    "or a file, such as my-skill/SKILL.md, to read it."
)
SKILL_FILES_OFFSET_DESCRIPTION = (
    "In a list of skills, the skills to skip; in a file, the character to start from."
)

SKILL_APPLY_PATCH_DESCRIPTION = """Creates and edits skills in the user's skill library with a patch, a stripped-down, file-oriented diff:

*** Begin Patch
[ one or more file sections ]
*** End Patch

Each file section starts with one of three headers:

*** Add File: <path> - create a new file. Every following line is a + line (the initial contents).
*** Delete File: <path> - remove an existing file. Nothing follows.
*** Update File: <path> - patch an existing file in place, optionally followed by *** Move to: <new path> to rename it in the same skill.

An update has one or more hunks, each introduced by @@ (optionally followed by a heading). Within a hunk each line starts with " " (context), "-" (removed) or "+" (added). Show 3 lines of context above and below each change. Hunks go in file order; each changes the first match after the previous one. If that is the wrong place, add context, or put the enclosing heading after the first @@ under it. Read a file with {files} first.

{rules}

Example:

*** Begin Patch
*** Add File: release-notes/SKILL.md
+---
+name: release-notes
+description: Write release notes. Use when the user asks for them.
+---
+
+Group the changes by area.
*** Update File: standup/SKILL.md
@@ ## Format
-Keep each update to three bullets.
+Keep each update to five bullets.
*** End Patch
"""

SKILL_EDIT_DESCRIPTION = """Performs exact string replacements in a file of a skill in the user's skill library.

Usage:
- Read the file with {files} first. `old_string` must match the file exactly, including indentation.
- The edit will FAIL if `old_string` is not unique in the file. Either provide a larger string with more surrounding context to make it unique or use `replace_all` to change every instance of `old_string`.
- An empty `old_string` creates the file with `new_string` as its contents; for `<new-skill>/SKILL.md` it creates the skill. It fails when the file exists and is not empty.

{rules}"""

SKILL_WRITE_DESCRIPTION = """Writes a file of a skill in the user's skill library, overwriting the existing file if there is one at the path. Writing `<new-skill>/SKILL.md` creates the skill.

Usage:
- Read an existing file with {files} first: the write replaces all of its text.
- Prefer {edit} for changes to an existing file: it sends only the changed text.

{rules}"""

SKILL_FILE_PATH_DESCRIPTION = (
    "Path of the skill file: <skill folder>/<file>, such as my-skill/SKILL.md."
)

# The result of a call that a lost server left running: the change may be
# saved or not.
SKILL_CHANGE_INTERRUPTED = (
    "The skill change was interrupted and may not be saved. Read the skill "
    "with {files} before you change it again."
)
