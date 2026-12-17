"""The single permission table for group resources (plan section 5.1).

Staff roles are ``admin``, ``teacher``, and ``ta``. A staff account is judged
only by the staff column, even when that account also has a membership row.
Students are judged by the member column, and only when they belong to the
group. Callers must use these helpers instead of re-implementing the table.

``permits`` does not look at ``archived``. Join and registration reject
archived groups themselves; later write endpoints can do the same.

Typical FastAPI use (see ``harness.api.deps.require_group``)::

    @router.get("/{gid}/messages")
    def list_messages(
        access: Annotated[GroupAccess, Depends(require_group(CHAT, Action.READ))],
    ):
        group_id = access.group_id  # id loaded from common.db

Member levels:

- ``READ`` can read
- ``STATUS`` can read and change task status, but not otherwise write
- ``WRITE`` can read, change status, and write

Staff levels:

- ``NONE`` is forbidden for every action, including read
- ``READ`` is read-only
- ``WRITE`` can read and write (no current resource uses this)
"""

from dataclasses import dataclass
from enum import Enum

STAFF_ROLES = frozenset({"admin", "teacher", "ta"})


class Action(Enum):
    READ = "read"
    STATUS = "status"
    WRITE = "write"


class MemberAccess(Enum):
    NONE = "none"
    READ = "read"
    STATUS = "status"
    WRITE = "write"


class StaffAccess(Enum):
    NONE = "none"
    READ = "read"
    WRITE = "write"


@dataclass(frozen=True)
class ResourcePolicy:
    member: MemberAccess
    staff: StaffAccess


# One policy per row of the group-resource table.
GROUP_INFO = ResourcePolicy(MemberAccess.READ, StaffAccess.READ)
CHAT = ResourcePolicy(MemberAccess.WRITE, StaffAccess.NONE)
TASKS = ResourcePolicy(MemberAccess.STATUS, StaffAccess.READ)
# Use when HARNESS_ALLOW_MEMBER_TASK_EDIT is on. Staff stay read-only.
TASKS_MEMBER_EDIT = ResourcePolicy(MemberAccess.WRITE, StaffAccess.READ)
REPORTS = ResourcePolicy(MemberAccess.WRITE, StaffAccess.READ)
FILES = ResourcePolicy(MemberAccess.WRITE, StaffAccess.NONE)
GITHUB = ResourcePolicy(MemberAccess.WRITE, StaffAccess.READ)


def is_staff(role: str) -> bool:
    return role in STAFF_ROLES


def can_manage_groups(role: str) -> bool:
    """Rename, archive, and remove members. Admin, teacher, and ta are the same."""
    return role in STAFF_ROLES


def can_create_group(role: str) -> bool:
    """Students and staff may create a group."""
    return role == "student" or role in STAFF_ROLES


def can_regenerate_invite(role: str, *, is_member: bool) -> bool:
    """Staff, or a student who belongs to the group."""
    if role in STAFF_ROLES:
        return True
    return role == "student" and is_member


def can_leave_group(role: str, *, is_member: bool) -> bool:
    """Only a student who belongs to the group may leave it."""
    return role == "student" and is_member


def can_admin_users(role: str) -> bool:
    return role == "admin"


def can_read_overview(role: str) -> bool:
    return role in STAFF_ROLES


def permits(policy: ResourcePolicy, action: Action, role: str, *, is_member: bool) -> bool:
    """Return whether ``role`` may perform ``action`` on a resource with ``policy``."""
    if role in STAFF_ROLES:
        return _staff_can(policy.staff, action)
    if role == "student" and is_member:
        return _member_can(policy.member, action)
    return False


def _member_can(level: MemberAccess, action: Action) -> bool:
    if level is MemberAccess.NONE:
        return False
    if action is Action.READ:
        return level in (MemberAccess.READ, MemberAccess.STATUS, MemberAccess.WRITE)
    if action is Action.STATUS:
        return level in (MemberAccess.STATUS, MemberAccess.WRITE)
    if action is Action.WRITE:
        return level is MemberAccess.WRITE
    return False


def _staff_can(level: StaffAccess, action: Action) -> bool:
    if level is StaffAccess.NONE:
        return False
    if action is Action.READ:
        return level in (StaffAccess.READ, StaffAccess.WRITE)
    return level is StaffAccess.WRITE
