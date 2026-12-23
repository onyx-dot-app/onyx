from onyx.library.collab.formats.base import FileFormat


class OpaqueFormat(FileFormat):
    """A file type with no format: no merge, no small edits, no change list."""

    name = "opaque"
    mergeable = False
