from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from .account_emails import (
    send_verification_email,send_application_declined_email,send_application_approved_email,send_invite_email,send_password_reset_email,send_password_changed_email
)
from .models import User
from .sessions import logout_everywhere

Status = User.ApprovalStatus

def _require(condition,message):
    if not condition :
        raise ValidationError({'detail':message})

def _require_managable(actor,user,verb):
    """Super admins can manage everyone except themselves and other super admins."""
    _require(user.pk != actor.pk, f"You can't {verb} your own account.")
    _require(not user.is_super_admin, 'Super admin accounts are managed in Django admin.')


def invite_user(admin,name,email,role=User.Role.CONTRIBUTOR):
    with transaction.atomic():
        user = User.objects.create_user(email=email,password=None,name=name)
        user.role = role
        user.approval_status = Status.APPROVED
        user.approved_by = admin
        user.approved_at = timezone.now()
        user.save()
        send_invite_email(user,inviter_name=admin.name)
    return user

def approve_application(admin,user):
    _require(user.approval_status == Status.PENDING , 'Only pending application can be approved.')
    _require(user.email_verified,"This applicant hasn't confirmed their email yet.")

    with transaction.atomic():
        user.approval_status = Status.APPROVED
        user.approved_by = admin
        user.approved_at = timezone.now()
        user.save(update_fields=['approval_status', 'approved_by', 'approved_at'])
        send_application_approved_email(user)
    return user


def decline_application(user,reason=''):
    _require(user.approval_status == Status.PENDING,'Only pending applications can be declined.')

    with transaction.atomic():
        send_application_declined_email(user.email,user.name,reason.strip())
        user.delete() #no content exist

def deactivate_user(admin,user):
    _require_managable(admin,user,'deactivate')
    _require(user.is_active,'This account is already deactivated.')

    with transaction.atomic():
        user.is_active = False
        user.save(update_fields=['is_active'])
        logout_everywhere(user)  #refresh tokens cancelled.
    return user

def reactivate_user(admin,user):
    _require_managable(admin, user, 'reactivate')
    _require(not user.is_active, 'This account is already active.')
    user.is_active = True
    user.save(update_fields=['is_active'])
    return user

def send_password_link(admin,user):
    _require_managable(admin, user, 'send a password link to')
    _require(user.is_active and user.is_approved,'Only active,approved account can be sent a password link.')

    with transaction.atomic():
        if user.has_usable_password():
            send_password_reset_email(user)
        else:
             # invited but never set a password: send the invitation again
            send_invite_email(user,inviter_name=admin.name)

def delete_user(admin,user):
    "permenant . only for accounts with no content"
    from apps.blogs.models import Blog
    from apps.videos.models import Video
    from apps.media_assets.models import Media_asset

    _require_managable(admin,user,'delete')

    has_content = (
        Blog.objects.filter(contributor=user).exists()
        or Video.objects.filter(contributor=user).exists()
        or Media_asset.objects.filter(uploaded_by=user).exists()
    )

    _require(not has_content, 'This account has content. Deactivate it instead.')

    user.delete()