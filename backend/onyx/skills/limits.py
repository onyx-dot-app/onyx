"""Per-user skill limits.

A user's own write may not move them from within the write limits to past
them. The run-time limits are larger: a user past the write limits, for
example after a group join, still loads every skill that fits in them
(``onyx.skills.skill_files``).
"""

from typing import Final

from onyx.server.features.sandbox.image.sandbox_daemon.extract import (
    MAX_BUNDLE_BYTES,
)
from onyx.skills.models import SkillUsage

SKILL_WRITE_MAX_BYTES: Final[int] = 500 * 1024 * 1024
SKILL_WRITE_MAX_FILES: Final[int] = 5_000

# A 1 GB sandbox disk held 1,000 MB of skills. The spare 100 MB also holds
# the disk blocks of up to 10,000 small files. It is the push transport cap
# too, so the sandbox daemon's constant is the one source.
SKILL_RUNTIME_MAX_BYTES: Final[int] = MAX_BUNDLE_BYTES
SKILL_RUNTIME_MAX_FILES: Final[int] = 10_000

# The MCP Skills extension (SEP-2640) serves a skill of at most 16 MiB and
# 512 files.
SKILL_DOWNLOAD_MAX_BYTES: Final[int] = 16 * 1024 * 1024
SKILL_DOWNLOAD_MAX_FILES: Final[int] = 512


def is_over_write_limit(usage: SkillUsage) -> bool:
    return usage.bytes > SKILL_WRITE_MAX_BYTES or usage.files > SKILL_WRITE_MAX_FILES
