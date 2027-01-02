"""Per-user skill limits.

A user's own write may not move them from within the write limits to past
them. The run-time limits are larger: a user past the write limits, for
example after a group join, still loads every skill that fits in them
(``onyx.skills.skill_files``).
"""

from typing import Final

from onyx.skills.models import SkillUsage

SKILL_WRITE_MAX_BYTES: Final[int] = 500 * 1024 * 1024
SKILL_WRITE_MAX_FILES: Final[int] = 5_000

# Reserve 100 MiB on the sandbox disk for block overhead on small files.
SKILL_RUNTIME_MAX_BYTES: Final[int] = 900 * 1024 * 1024
SKILL_RUNTIME_MAX_FILES: Final[int] = 10_000

# The MCP Skills extension (SEP-2640) serves a skill of at most 16 MiB and
# 512 files.
SKILL_DOWNLOAD_MAX_BYTES: Final[int] = 16 * 1024 * 1024
SKILL_DOWNLOAD_MAX_FILES: Final[int] = 512


def is_over_write_limit(usage: SkillUsage) -> bool:
    return usage.bytes > SKILL_WRITE_MAX_BYTES or usage.files > SKILL_WRITE_MAX_FILES
