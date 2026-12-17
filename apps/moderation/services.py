from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from .models import ContentActivity, EditorialContent
from .rules import get_transition_denial

import logging
from botocore.exceptions import ClientError
from rest_framework.exceptions import ValidationError

logger = logging.getLogger(__name__)

Status = EditorialContent.Status
Action = ContentActivity.Action

# transition -> (target status, activity action)
TRANSITIONS = {
    'submit': (Status.PENDING, Action.SUBMITTED),
    'withdraw': (Status.DRAFT, Action.WITHDRAWN),
    'publish': (Status.PUBLISHED, Action.PUBLISHED),
    'request_changes': (Status.CHANGES_REQUESTED, Action.CHANGES_REQUESTED),   # back to the author
    'reject': (Status.REJECTED, Action.REJECTED),                              # final
    'archive': (Status.ARCHIVED, Action.ARCHIVED),
    'restore': (Status.PUBLISHED, Action.RESTORED),
}


# both tell the author why
REASON_REQUIRED = {
    'request_changes': 'Tell the author what needs to change.',
    'reject': 'A reason is required when rejecting content.',
}


def perform_transition(content, user, transition, reason=''):
    """
    The only code path that changes an editorial content's status.
    Locks the row, checks rules, validates completeness, updates tracking
    fields, and logs the activity, all in one transaction.
    """
    if transition not in TRANSITIONS:
        raise ValidationError({'detail': 'Unknown action.'})

    target_status, activity_action = TRANSITIONS[transition]
    reason = (reason or '').strip()

    with transaction.atomic():
        # Re-read under a row lock so concurrent actions see the latest status.
        locked = type(content).objects.select_for_update().get(pk=content.pk)

        denial = get_transition_denial(user, locked, transition)
        if denial:
            raise PermissionDenied(denial)

        if transition in ('submit', 'publish'):
            # an admin publishing an incomplete item (e.g. its image was deleted
            # while it waited for review) gets "... before publishing."
            action = 'publishing' if transition == 'publish' else 'submitting'
            errors = locked.get_submission_errors(action)
            if errors:
                raise ValidationError(errors)

        if transition in REASON_REQUIRED and not reason:
            raise ValidationError({'reason': REASON_REQUIRED[transition]})

        from_status = locked.status
        now = timezone.now()
        update_fields = ['status', 'updated_at']

        if transition == 'submit':
            locked.submitted_at = now
            locked.rejection_reason = ''  # previous reason is kept in the activity log
            locked.edited_after_submission_at = None   # a fresh submission
            update_fields += ['submitted_at', 'rejection_reason', 'edited_after_submission_at']

        elif transition == 'withdraw':
            locked.submitted_at = None
            locked.edited_after_submission_at = None
            update_fields += ['submitted_at', 'edited_after_submission_at']

        elif transition == 'publish':
            locked.reviewed_by = user
            locked.reviewed_at = now
            locked.rejection_reason = ''
            update_fields += ['reviewed_by', 'reviewed_at', 'rejection_reason']
            if locked.published_at is None:
                # first publish only; restore keeps the original date
                locked.published_at = now
                update_fields.append('published_at')

        elif transition in REASON_REQUIRED:
            locked.reviewed_by = user
            locked.reviewed_at = now
            locked.rejection_reason = reason
            update_fields += ['reviewed_by', 'reviewed_at', 'rejection_reason']

        # archive / restore: status change only

        locked.status = target_status
        locked.save(update_fields=update_fields)

        try:
            locked.on_status_change(from_status, locked.status)
        except ClientError:
            logger.exception('Status side effects failed for %s %s', type(locked).__name__, locked.pk)
            raise ValidationError({'detail': "Couldn't update the public video files. Please try again."})

        ContentActivity.record(
            locked,
            user,
            activity_action,
            from_status=from_status,
            to_status=target_status,
            note=reason if transition in REASON_REQUIRED else '',
        )

        from apps.notifications.services import notify_transition
        notify_transition(locked,user,transition,reason)

        # Phase 3: transaction.on_commit(lambda: notify_transition(locked, user, transition))

    return locked