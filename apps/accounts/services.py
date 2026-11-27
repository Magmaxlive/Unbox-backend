from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from .account_emails import (
    send_verification_email,send_application_declined_email,send_application_approved_email,send_invite_email
)
from .models import User
from .sessions import logout_everywhere

Status = User.ApprovalStatus

def _require(condition,message):
    if not condition :
        raise ValidationError({'detail':message})


def invite_contributor(admin,name,email):
    with transaction.atomic():
        user = User.objects.create_user(email=email,password=None,name=name)
        user.role = User.Role.CONTRIBUTOR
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