import pytest
from httpx2 import HTTPStatusError

from tests.integration.common_utils.managers.project import ProjectManager
from tests.integration.common_utils.managers.user import UserManager
from tests.integration.common_utils.test_models import DATestUser


def _ids(user: DATestUser) -> list[int]:
    return [project.id for project in ProjectManager.get_all(user)]


def test_project_order_is_the_users(reset: None, admin_user: DATestUser) -> None:  # noqa: ARG001
    first = ProjectManager.create("First", admin_user)
    second = ProjectManager.create("Second", admin_user)
    third = ProjectManager.create("Third", admin_user)
    # With no order set, the oldest project is first.
    assert _ids(admin_user) == [first.id, second.id, third.id]

    returned = ProjectManager.set_order([third.id, first.id, second.id], admin_user)
    assert [project.id for project in returned] == [third.id, first.id, second.id]
    assert _ids(admin_user) == [third.id, first.id, second.id]

    # A change to a project does not move it.
    ProjectManager.set_instructions(second.id, "Answer in French.", admin_user)
    assert _ids(admin_user) == [third.id, first.id, second.id]

    # A new project has no place, so it comes last.
    fourth = ProjectManager.create("Fourth", admin_user)
    assert _ids(admin_user) == [third.id, first.id, second.id, fourth.id]

    # So does a project that the order leaves out.
    ProjectManager.set_order([fourth.id, second.id, first.id], admin_user)
    assert _ids(admin_user) == [fourth.id, second.id, first.id, third.id]


def test_project_order_refuses_bad_lists(reset: None, admin_user: DATestUser) -> None:  # noqa: ARG001
    other_user = UserManager.create(name="other_user")
    own = ProjectManager.create("Own", admin_user)
    foreign = ProjectManager.create("Foreign", other_user)

    with pytest.raises(HTTPStatusError) as not_owned:
        ProjectManager.set_order([own.id, foreign.id], admin_user)
    assert not_owned.value.response.status_code == 400

    with pytest.raises(HTTPStatusError) as repeated:
        ProjectManager.set_order([own.id, own.id], admin_user)
    assert repeated.value.response.status_code == 400

    assert _ids(admin_user) == [own.id]
    assert _ids(other_user) == [foreign.id]
