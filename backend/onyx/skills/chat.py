"""The skills a chat agent can use: their catalog in its prompt, and what a
message picks."""

from collections.abc import Callable, Mapping, Sequence
from itertools import accumulate
from typing import Final
from uuid import UUID

from sqlalchemy.orm import Session

from onyx.chat.mention_models import (
    AcceptedPicks,
    FileMention,
    IntegrationMention,
    Mention,
    PickedSkillMessage,
    RecordedFileMention,
    RecordedIntegrationMention,
    RecordedMention,
    RecordedSkillMention,
    SkillMention,
)
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.skill import find_chat_skill
from onyx.db.users import fetch_user_by_id
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.natural_language_processing.utils import get_tokenizer
from onyx.prompts.skill_prompts import (
    MENTIONED_SKILL_PROMPT,
    MENTIONED_SKILL_TRUNCATED_NOTE,
    SKILLS_CATALOG_PROMPT,
    SKILLS_OMITTED_LINE,
)
from onyx.skills.built_in import BUILT_IN_SKILLS, DEEP_RESEARCH_SKILL_ID
from onyx.skills.content import read_chat_skills_md
from onyx.skills.models import ChatSkill, ChatSkillFiles
from onyx.skills.naming import built_in_skill_address
from onyx.tools.constants import (
    LOAD_SKILL_TOOL_NAME,
    SKILLS_LIST_TOOL_NAME,
)

# Codex limits: the catalog's skill lines use at most 2% of the context
# window, at four UTF-8 bytes a token counted for each line with its newline;
# one description at most 1,024 characters; and a picked SKILL.md at most
# 8,000 bytes.
CATALOG_CONTEXT_PERCENT: Final = 2
MAX_CATALOG_DESCRIPTION_CHARS: Final = 1024
MAX_SKILL_PROMPT_BYTES: Final = 8000
_BYTES_PER_TOKEN: Final = 4
_ELLIPSIS: Final = "..."
# The skill that starts a run, in the deep-research built-in plugin.
DEEP_RESEARCH_SKILL_NAME: Final = built_in_skill_address(
    DEEP_RESEARCH_SKILL_ID, "skills/run", "run"
).name


def truncate_catalog_description(description: str) -> str:
    """The description cut to the catalog's limit, with an ellipsis where it
    is cut."""
    if len(description) <= MAX_CATALOG_DESCRIPTION_CHARS:
        return description
    return description[: MAX_CATALOG_DESCRIPTION_CHARS - len(_ELLIPSIS)] + _ELLIPSIS


def _catalog_line_tokens(line_bytes: int) -> int:
    """Codex's cost of a catalog line of this many bytes and its newline."""
    return (line_bytes + _BYTES_PER_TOKEN) // _BYTES_PER_TOKEN


def render_skills_catalog(
    skills: Sequence[ChatSkill],
    context_window_tokens: int,
    *,
    read_tool_name: str,
    called_name: Callable[[str], str],
) -> str | None:
    """The catalog of skill names and descriptions, each skill's short
    description when it has one, fit to its budget as Codex fits it. Its
    instructions name the skill tools by `called_name`: the agent's name for
    a tool, such as its code mode function. `read_tool_name` is the skill
    read tool's name in the model's shape (SKILL_READ_SHAPES).

    Over budget, each skill in turn gets one more description character until
    no more fit; a description cut for the budget has no ellipsis. If names
    alone do not fit, the skills that fit are listed and a last line counts
    the rest. If not even that line fits, there is no catalog."""
    if not skills:
        return None
    budget = max(context_window_tokens * CATALOG_CONTEXT_PERCENT // 100, 1)
    descriptions = [skill.short_description or skill.description for skill in skills]
    capped = [truncate_catalog_description(text) for text in descriptions]
    # The bytes of each description cut to k characters. A cut before the
    # cap keeps no part of the cap's ellipsis.
    description_bytes = [
        [
            *accumulate(
                (len(char.encode()) for char in text[: len(cap) - 1]), initial=0
            ),
            len(cap.encode()),
        ]
        for text, cap in zip(descriptions, capped, strict=True)
    ]
    name_bytes = [len(f"- {skill.name}".encode()) for skill in skills]

    def line_tokens(index: int, chars: int) -> int:
        return _catalog_line_tokens(
            name_bytes[index]
            + (len(": ") + description_bytes[index][chars] if chars else 0)
        )

    def catalog(lines: Sequence[str]) -> str:
        return SKILLS_CATALOG_PROMPT.format(
            skills="\n".join(lines),
            read_tool=called_name(read_tool_name),
            list_tool=called_name(SKILLS_LIST_TOOL_NAME),
            load_tool=called_name(LOAD_SKILL_TOOL_NAME),
        )

    def line(index: int, chars: int) -> str:
        if not chars:
            return f"- {skills[index].name}"
        text = (
            capped[index]
            if chars == len(capped[index])
            else descriptions[index][:chars]
        )
        return f"- {skills[index].name}: {text}"

    full = [len(cap) for cap in capped]
    if sum(map(line_tokens, range(len(skills)), full)) <= budget:
        return catalog(list(map(line, range(len(skills)), full)))
    remaining = budget - sum(line_tokens(index, 0) for index in range(len(skills)))
    if remaining >= 0:
        chars = [0] * len(skills)
        changed = True
        while changed:
            changed = False
            for index, count in enumerate(chars):
                if count == full[index]:
                    continue
                cost = line_tokens(index, count + 1) - line_tokens(index, count)
                if cost <= remaining:
                    chars[index] = count + 1
                    remaining -= cost
                    changed = True
        return catalog(list(map(line, range(len(skills)), chars)))

    kept: list[int] = []
    used = 0
    for index in range(len(skills)):
        if used + line_tokens(index, 0) <= budget:
            kept.append(index)
            used += line_tokens(index, 0)
    while True:
        count = len(skills) - len(kept)
        omitted_line = SKILLS_OMITTED_LINE.format(
            count=count, skills="skill" if count == 1 else "skills"
        )
        if used + _catalog_line_tokens(len(omitted_line.encode())) <= budget:
            break
        if not kept:
            return None
        used -= line_tokens(kept.pop(), 0)
    return catalog([*(line(index, 0) for index in kept), omitted_line])


def accept_picks(
    picks: Sequence[Sequence[Mention]],
    skills: Sequence[ChatSkill],
    integrations: Mapping[int, RecordedIntegrationMention],
    files: Mapping[UUID, RecordedFileMention],
    user_id: UUID,
    db_session: Session,
    *,
    with_sandbox: bool,
) -> list[AcceptedPicks]:
    """Resolve what each message picked, from one read with the user's
    current access, in the order the message picked them.

    `skills` is the list the message is accepted against: the turn's, or the
    running response's. A skill pick is recorded at that version, with the
    `<skill>` message it gives the model: the whole SKILL.md, cut to
    `MAX_SKILL_PROMPT_BYTES` with a note where the rest begins, and its token
    count. `integrations` holds the records of the agent's integrations that
    the user can use, and `files` those of the picked Library files that the
    user can read; an integration or file pick is recorded as its record
    says. A
    pick that the user cannot use, or a skill whose SKILL.md cannot be read,
    is left out, so the message does not apply it; a repeated pick counts
    once."""
    by_name = {skill.name: skill for skill in skills}
    readable = read_chat_skills_md(
        {
            by_name[mention.name]
            for mentions in picks
            for mention in mentions
            if isinstance(mention, SkillMention) and mention.name in by_name
        },
        user_id,
        db_session,
        with_sandbox=with_sandbox,
    )
    tokenizer = get_tokenizer(None, None)
    accepted: list[AcceptedPicks] = []
    for mentions in picks:
        message = AcceptedPicks()
        seen: set[str | int | UUID] = set()
        for mention in mentions:
            # An integration or a file is the same pick whatever name the
            # client sent.
            key = (
                mention.integration_id
                if isinstance(mention, IntegrationMention)
                else mention.library_file_id
                if isinstance(mention, FileMention)
                else mention.name
            )
            if key in seen:
                continue
            seen.add(key)
            if isinstance(mention, IntegrationMention | FileMention):
                record = (
                    integrations.get(mention.integration_id)
                    if isinstance(mention, IntegrationMention)
                    else files.get(mention.library_file_id)
                )
                if record is not None:
                    message.mentions.append(record)
                continue
            skill = by_name.get(mention.name)
            text = (
                readable.get((skill.version_id, skill.path))
                if skill is not None
                else None
            )
            if skill is None or text is None:
                continue
            version_id = skill.version_id
            if len(encoded := text.encode()) > MAX_SKILL_PROMPT_BYTES:
                kept = encoded[:MAX_SKILL_PROMPT_BYTES].decode(errors="ignore")
                text = kept + MENTIONED_SKILL_TRUNCATED_NOTE.format(
                    name=mention.name, start_char=len(kept)
                )
            content = MENTIONED_SKILL_PROMPT.format(
                name=mention.name, instructions=text
            )
            message.mentions.append(
                RecordedSkillMention(
                    name=mention.name, version_id=version_id, path=skill.path
                )
            )
            message.skill_messages.append(
                PickedSkillMessage(
                    version_id=version_id,
                    path=skill.path,
                    content=content,
                    token_count=len(tokenizer.encode(content)),
                )
            )
        accepted.append(message)
    return accepted


def regenerated_research_pick(
    requested: Sequence[Mention], recorded: Sequence[RecordedMention]
) -> list[Mention]:
    """The deep research pick that a regeneration adds to its question's
    recorded picks. Empty when the request has none or the question has it."""
    if picks_deep_research(recorded):
        return []
    picked: list[Mention] = [
        mention
        for mention in requested
        if mention.type == "skill" and mention.name == DEEP_RESEARCH_SKILL_NAME
    ]
    return picked[:1]


def picks_deep_research(
    mentions: Sequence[Mention] | Sequence[RecordedMention],
) -> bool:
    return any(
        mention.type == "skill" and mention.name == DEEP_RESEARCH_SKILL_NAME
        for mention in mentions
    )


def with_deep_research_pick(mentions: Sequence[Mention]) -> list[Mention]:
    """The mentions with one pick of the deep research skill, first as the
    web sends it."""
    if picks_deep_research(mentions):
        return list(mentions)
    return [SkillMention(name=DEEP_RESEARCH_SKILL_NAME), *mentions]


def require_deep_research_pick(
    picked: Sequence[Mention], accepted: AcceptedPicks, db_session: Session
) -> None:
    """Refuse a question whose pick of the deep research skill was left out.
    The user asked for research, so a plain answer is not what they sent."""
    if not picks_deep_research(picked) or picks_deep_research(accepted.mentions):
        return
    require_deep_research_available(db_session)
    raise OnyxError(
        OnyxErrorCode.BAD_REQUEST,
        "Deep research cannot run for this message.",
    )


def require_deep_research_available(db_session: Session) -> None:
    """Refuse a research run while deep research is turned off."""
    deep_research = BUILT_IN_SKILLS[DEEP_RESEARCH_SKILL_ID]
    if not deep_research.is_available(db_session):
        raise OnyxError(
            OnyxErrorCode.FEATURE_DISABLED, deep_research.unavailable_reason
        )


class SkillLoadError(Exception):
    """A chat skill whose files cannot be loaded: the user has no skill of
    that name, or its files cannot be read."""


def load_chat_skill_files(user_id: UUID, name: str) -> ChatSkillFiles:
    """The files of the user's chat skill `name`, at the version the user
    runs now. Raises SkillLoadError for an unknown or unreadable skill."""
    from onyx.skills.skill_files import build_chat_skill_files

    with get_session_with_current_tenant() as db_session:
        user = fetch_user_by_id(db_session, user_id)
        skill = (
            find_chat_skill(name, db_session, user, with_sandbox=True)
            if user is not None
            else None
        )
        if user is None or skill is None:
            raise SkillLoadError(f"No skill is named '{name}'.")
        files = build_chat_skill_files(skill, user, db_session)
    if files is None:
        raise SkillLoadError(f"The files of skill '{name}' cannot be read now.")
    return files
