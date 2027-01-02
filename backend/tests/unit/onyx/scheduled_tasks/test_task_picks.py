import pytest

from onyx.chat.mention_models import IntegrationMention, PromptMention, SkillMention
from onyx.scheduled_tasks.operations import _mentions_in_prompt


@pytest.mark.parametrize(
    ("prompt", "kept"),
    [
        ("Use /pptx.", ["pptx"]),
        ("(/pptx) first", ["pptx"]),
        ("Use /pptx-other or a/pptx", []),
        ("Make /pptx-notes", ["pptx-notes"]),
        ("Make /pptx and /pptx-notes", ["pptx", "pptx-notes"]),
        ("Save it to /Google Drive, then stop", ["Google Drive"]),
        ("/pptx를 사용", ["pptx"]),
        ("使用/pptx。", ["pptx"]),
        ("（/pptx）", ["pptx"]),
        ("/카페에 저장", []),
        ("/카페。", ["카페"]),
    ],
)
def test_a_pick_stays_while_its_name_is_a_whole_word(
    prompt: str, kept: list[str]
) -> None:
    picks: list[PromptMention] = [
        SkillMention(name="pptx"),
        SkillMention(name="pptx-notes"),
        IntegrationMention(integration_id=7, name="Google Drive"),
        IntegrationMention(integration_id=8, name="카페"),
    ]
    assert [pick.name for pick in _mentions_in_prompt(prompt, picks)] == kept
