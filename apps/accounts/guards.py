"""Never leave Unbox without an active super admin."""

LAST_SUPER_ADMIN_MESSAGE = (
    "This is the last active super admin. Make someone else a super admin first, "
    "otherwise nobody will be able to sign in to Django admin."
)


def is_active_super_admin(*, is_superuser, is_staff, is_active, role):
    from .models import User
    return bool(is_superuser and is_staff and is_active and role == User.Role.ADMIN)


def other_active_super_admins_exist(user):
    from .models import User
    return (
        User.objects.filter(is_superuser=True, is_staff=True, is_active=True, role=User.Role.ADMIN)
        .exclude(pk=user.pk)
        .exists()
    )