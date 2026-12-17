"""
Who can see and do what with review comments.

  see       admins: every comment on anything they can see (drafts of others
            stay private); authors: the non-internal ones on their own items
  write     admins on anything they can see; the author on their own item
            (their comments are never internal)
  edit      the comment's writer, within 15 minutes
  delete    the writer within 15 minutes; any admin, any time
"""

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from apps.moderation.rules import get_view_denial, is_admin
from apps.revisions import services as revision_services
from apps.revisions.models import Revision

from .models import ReviewComment

EDIT_CLOSED = 'Comments can only be changed for 15 minutes after posting.'


def target_field(target):
    return 'revision' if isinstance(target, Revision) else target._meta.model_name


def target_author_id(target):
    return target.author_id if isinstance(target, Revision) else target.contributor_id


def can_see_target(user, target):
    if isinstance(target, Revision):
        return revision_services.can_view(user, target)
    return get_view_denial(user, target) is None


def can_see_comment(user, comment):
    return can_see_target(user, comment.target) and (is_admin(user) or not comment.internal)


def comments_for(user, target):
    """The comments this user may read, oldest first (newest last)."""
    comments = ReviewComment.objects.filter(**{target_field(target): target}).select_related('author')
    return comments if is_admin(user) else comments.filter(internal=False)


def can_edit(user, comment, now=None):
    return comment.author_id == user.id and (now or timezone.now()) < comment.editable_until


def can_delete(user, comment, now=None):
    return is_admin(user) or can_edit(user, comment, now)


def add_comment(user, target, body, internal=False):
    if not can_see_target(user, target):
        raise NotFound()
    admin = is_admin(user)
    if not admin and target_author_id(target) != user.id:
        raise PermissionDenied('Only admins and the author can comment here.')
    if internal and not admin:
        raise ValidationError({'internal': 'Only admins can add internal notes.'})

    with transaction.atomic():
        comment = ReviewComment.objects.create(
            author=user, body=body, internal=internal, **{target_field(target): target},
        )
        from apps.notifications.services import notify_comment
        notify_comment(comment, target)
    return comment


def edit_comment(user, comment, body):
    if not can_edit(user, comment):
        raise PermissionDenied(
            EDIT_CLOSED if comment.author_id == user.id else 'You can only edit your own comments.'
        )
    if body != comment.body:
        comment.body = body
        comment.edited_at = timezone.now()
        comment.save(update_fields=['body', 'edited_at', 'updated_at'])
    return comment


def delete_comment(user, comment):
    if not can_delete(user, comment):
        raise PermissionDenied(
            EDIT_CLOSED if comment.author_id == user.id else 'You can only delete your own comments.'
        )
    comment.delete()
