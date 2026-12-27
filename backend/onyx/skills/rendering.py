"""The ``${CLAUDE_SKILL_DIR}`` placeholder of a skill's Markdown files."""

CLAUDE_SKILL_DIR_PLACEHOLDER = "${CLAUDE_SKILL_DIR}"


def resolve_skill_dir_placeholder(skill_md: str, skill_dir: str) -> str:
    """Replace each ``${CLAUDE_SKILL_DIR}`` with the skill's absolute folder."""
    return skill_md.replace(CLAUDE_SKILL_DIR_PLACEHOLDER, skill_dir)
