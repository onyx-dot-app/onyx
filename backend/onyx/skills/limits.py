"""Per-user skill limits.

A user's own write may not move them from within the write limits to past
them. The run-time limits are larger: a user past the write limits, for
example after a group join, still loads every skill that fits in them
(``onyx.skills.skill_files``).
"""

from typing import Final

from onyx.skills.models import SkillUsage

# Largest single skill file a sandbox loads.
MAX_FILE_BYTES: Final[int] = 25 * 1024 * 1024
# Largest uncompressed total of skill files a sandbox loads.
MAX_BUNDLE_BYTES: Final[int] = 900 * 1024 * 1024

SKILL_WRITE_MAX_BYTES: Final[int] = 500 * 1024 * 1024
SKILL_WRITE_MAX_FILES: Final[int] = 5_000

# A 1 GB sandbox disk held 1,000 MB of skills. The spare 100 MB also holds
# the disk blocks of up to 10,000 small files.
SKILL_RUNTIME_MAX_BYTES: Final[int] = MAX_BUNDLE_BYTES
SKILL_RUNTIME_MAX_FILES: Final[int] = 10_000


def is_over_write_limit(usage: SkillUsage) -> bool:
    return usage.bytes > SKILL_WRITE_MAX_BYTES or usage.files > SKILL_WRITE_MAX_FILES
