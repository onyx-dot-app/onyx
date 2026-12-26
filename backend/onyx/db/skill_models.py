from uuid import UUID

from pydantic import BaseModel


class PluginRename(BaseModel):
    plugin_id: UUID
    old_name: str
    new_name: str


class PrivatePluginsTransfer(BaseModel):
    plugin_ids: list[UUID]
    renames: list[PluginRename]


class SkillReviewDeniedNotificationData(BaseModel):
    # Part of the notification's dedup key, so each denial notifies.
    review_request_id: UUID
    link: str
