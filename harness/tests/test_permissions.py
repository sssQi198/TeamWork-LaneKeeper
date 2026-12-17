"""The section 5.1 matrix lives in one function. Later milestones must keep using it."""

from harness.auth.permissions import (
    CHAT,
    FILES,
    GITHUB,
    GROUP_INFO,
    REPORTS,
    TASKS,
    TASKS_MEMBER_EDIT,
    Action,
    can_admin_users,
    can_create_group,
    can_leave_group,
    can_manage_groups,
    can_read_overview,
    can_regenerate_invite,
    permits,
)

# policy, action, role, is_member, expected
_CASES = [
    (GROUP_INFO, Action.READ, "student", True, True),
    (GROUP_INFO, Action.READ, "student", False, False),
    (GROUP_INFO, Action.READ, "teacher", False, True),
    (GROUP_INFO, Action.READ, "ta", False, True),
    (GROUP_INFO, Action.READ, "admin", False, True),
    (GROUP_INFO, Action.WRITE, "student", True, False),
    (GROUP_INFO, Action.WRITE, "teacher", True, False),
    (CHAT, Action.READ, "student", True, True),
    (CHAT, Action.WRITE, "student", True, True),
    (CHAT, Action.READ, "student", False, False),
    (CHAT, Action.READ, "teacher", True, False),
    (CHAT, Action.WRITE, "ta", True, False),
    (CHAT, Action.READ, "admin", False, False),
    (TASKS, Action.READ, "student", True, True),
    (TASKS, Action.STATUS, "student", True, True),
    (TASKS, Action.WRITE, "student", True, False),
    (TASKS, Action.READ, "teacher", False, True),
    (TASKS, Action.STATUS, "teacher", False, False),
    (TASKS, Action.WRITE, "ta", False, False),
    (TASKS_MEMBER_EDIT, Action.WRITE, "student", True, True),
    (TASKS_MEMBER_EDIT, Action.WRITE, "teacher", False, False),
    (TASKS_MEMBER_EDIT, Action.READ, "ta", False, True),
    (FILES, Action.READ, "teacher", True, False),
    (FILES, Action.WRITE, "student", True, True),
    (FILES, Action.READ, "student", False, False),
    (REPORTS, Action.READ, "ta", False, True),
    (REPORTS, Action.WRITE, "teacher", False, False),
    (REPORTS, Action.WRITE, "student", True, True),
    (REPORTS, Action.READ, "student", False, False),
    (GITHUB, Action.READ, "teacher", False, True),
    (GITHUB, Action.WRITE, "teacher", False, False),
    (GITHUB, Action.WRITE, "student", True, True),
    (GITHUB, Action.READ, "student", False, False),
    (CHAT, Action.READ, "nope", True, False),
]


def test_resource_matrix() -> None:
    for policy, action, role, is_member, expected in _CASES:
        assert permits(policy, action, role, is_member=is_member) is expected, (
            policy,
            action,
            role,
            is_member,
        )


def test_non_group_rules() -> None:
    for role in ("admin", "teacher", "ta"):
        assert can_manage_groups(role)
        assert can_create_group(role)
        assert can_regenerate_invite(role, is_member=False)
        assert not can_leave_group(role, is_member=True)
        assert not can_leave_group(role, is_member=False)
    assert not can_manage_groups("student")
    assert can_create_group("student")
    assert can_regenerate_invite("student", is_member=True)
    assert not can_regenerate_invite("student", is_member=False)
    assert can_leave_group("student", is_member=True)
    assert not can_leave_group("student", is_member=False)
    assert can_admin_users("admin")
    assert not can_admin_users("teacher")
    assert not can_admin_users("ta")
    assert not can_admin_users("student")
    assert can_read_overview("admin")
    assert can_read_overview("teacher")
    assert can_read_overview("ta")
    assert not can_read_overview("student")
