"""
The approval history of an item or of a set of proposed changes: the
activity log and the comments in one timeline, newest first, paged.

  GET /api/v1/<blogs|videos>/<id>/history/   the item's events (its revisions'
                                              events too) and its comments
  GET /api/v1/revisions/<id>/history/        that revision's events and comments

Same visibility as the item (or revision). Authors never get internal notes.
"""

from django.shortcuts import get_object_or_404
from rest_framework.exceptions import NotFound
from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView

from apps.comments.services import comments_for, can_see_target
from apps.core.pagination import StandardResultsPagination
from apps.revisions.models import Revision

from .models import ContentActivity


def _person(user):
    if user is None:
        return {'actor': None, 'actor_name': None, 'actor_role': None, 'actor_is_super_admin': False}
    return {
        'actor': str(user.pk),
        'actor_name': user.name,
        'actor_role': user.role,
        'actor_is_super_admin': user.is_superuser,
    }


def event_entry(activity):
    return {
        'id': str(activity.pk),
        'type': 'event',
        'action': activity.action,
        'label': activity.get_action_display(),
        **_person(activity.actor),
        'note': activity.note,                 # the reason, for changes requested / rejected
        'changed_fields': activity.changed_fields,
        'from_status': activity.from_status,
        'to_status': activity.to_status,
        'internal': False,
        'revision': str(activity.revision_id) if activity.revision_id else None,
        'created_at': activity.created_at,
    }


def comment_entry(comment):
    return {
        'id': str(comment.pk),
        'type': 'comment',
        'action': 'comment',
        'label': 'Internal note' if comment.internal else 'Comment',
        **_person(comment.author),
        'note': comment.body,
        'changed_fields': [],
        'from_status': '',
        'to_status': '',
        'internal': comment.internal,
        'revision': str(comment.revision_id) if comment.revision_id else None,
        'created_at': comment.created_at,
    }


def history(user, target):
    """Every entry this user may see, newest first."""
    if isinstance(target, Revision):
        events = ContentActivity.objects.filter(revision=target)
    else:
        events = ContentActivity.for_content(target)
    entries = [event_entry(a) for a in events.select_related('actor')]
    entries += [comment_entry(c) for c in comments_for(user, target)]
    entries.sort(key=lambda entry: (entry['created_at'], entry['id']), reverse=True)
    return entries


class HistoryView(APIView):
    permission_classes = [IsAuthenticated]
    pagination_class = StandardResultsPagination
    model = None   # Blog | Video | Revision

    def get_target(self):
        user = self.request.user
        if self.model is Revision:
            revision = get_object_or_404(Revision, pk=self.kwargs['id'])
            if not can_see_target(user, revision):
                raise NotFound()
            return revision
        # contributors: their own; admins: all but other people's drafts
        return get_object_or_404(self.model.objects.visible_to(user), pk=self.kwargs['id'])

    def get(self, request, id):
        entries = history(request.user, self.get_target())
        paginator = self.pagination_class()
        page = paginator.paginate_queryset(entries, request, view=self)
        return paginator.get_paginated_response(page)
