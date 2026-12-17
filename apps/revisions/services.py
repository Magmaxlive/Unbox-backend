"""
Revisions: a contributor's changes to their own published or archived item,
applied to the live item only when an admin approves them.

Every state change locks the revision row (and, when it touches the live item,
the item row too), like perform_transition does for items.
"""

import logging

from botocore.exceptions import ClientError
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from apps.media_assets.models import Media_asset
from apps.moderation.models import ContentActivity, EditorialContent
from apps.moderation.rules import is_admin, is_author

from .models import Revision

logger = logging.getLogger(__name__)

Status = Revision.Status
ItemStatus = EditorialContent.Status
Action = ContentActivity.Action

# the live field name (also used by the API) -> the revision attribute holding the proposal
FIELDS = {
    'blog': {'title': 'title', 'content': 'content', 'excerpt': 'excerpt', 'category': 'category', 'cover_image': 'image'},
    'video': {'title': 'title', 'description': 'description', 'category': 'category', 'thumbnail': 'image', 'source_url': 'source_url'},
}
RELATIONS = {'category', 'image'}   # compared by id
IMAGE_FIELD = {'blog': 'cover_image', 'video': 'thumbnail'}
REVISABLE_STATUSES = (ItemStatus.PUBLISHED, ItemStatus.ARCHIVED)
PROCESSING_STATUSES = (Media_asset.Status.UPLOADING, Media_asset.Status.PROCESSING)


def kind_of(item):
    return item._meta.model_name   # 'blog' | 'video'


def editable_fields(item):
    """Live field -> revision attribute, for this item (uploads have no link; embeds no file)."""
    fields = dict(FIELDS[kind_of(item)])
    if kind_of(item) == 'video' and item.source_type != item.SourceType.EMBED:
        fields.pop('source_url')
    return fields


def _live_value(item, field, attr):
    return getattr(item, f'{field}_id') if attr in RELATIONS else getattr(item, field)


def _proposed_value(revision, attr):
    return getattr(revision, f'{attr}_id') if attr in RELATIONS else getattr(revision, attr)


# ── who may ──

def get_propose_denial(user, item):
    """Why this user can't propose changes to this item, or None."""
    if not is_author(user, item):
        return 'Only the author can propose changes to this content.'
    if is_admin(user):
        return 'Admins edit content directly.'
    if item.status not in REVISABLE_STATUSES:
        return 'Changes go through review only for published or archived content. Edit it directly instead.'
    return None


def can_view(user, revision):
    """The author always; admins once it has been submitted (drafts are private, as for items)."""
    if revision.author_id == user.id:
        return True
    return is_admin(user) and revision.status != Status.DRAFT


def open_revision(item):
    return item.revisions.filter(status__in=Revision.OPEN_STATUSES).first()


# ── building and comparing ──

def new_revision(item, author):
    """A draft starting from the live values (unsaved)."""
    revision = Revision(author=author, **{kind_of(item): item})
    for field, attr in FIELDS[kind_of(item)].items():
        if attr in RELATIONS:
            setattr(revision, f'{attr}_id', getattr(item, f'{field}_id'))
        else:
            setattr(revision, attr, getattr(item, field))
    if kind_of(item) == 'video':
        revision.provider = item.provider
        revision.external_id = item.external_id
    return revision


def compute_changed_fields(revision, item=None, touched=()):
    """
    The live fields this revision changes (plus 'media_asset' for a new file).

    Only fields the author set count (`touched` now, or already proposed),
    and only while they differ from the live value. A field the author never
    set isn't a proposal, even if the live item changed since (an admin's
    direct edit): approving must not undo it.
    """
    item = item or revision.item
    candidates = set(revision.changed_fields) | set(touched)
    changed = [
        field for field, attr in editable_fields(item).items()
        if field in candidates and _live_value(item, field, attr) != _proposed_value(revision, attr)
    ]
    if revision.media_asset_id and revision.media_asset_id != getattr(item, 'media_asset_id', None):
        changed.append('media_asset')
    return changed


def merged_item(revision):
    """
    A fresh, unsaved copy of the live item with the proposed changes applied,
    for the submission checks ("would the result be complete?").
    """
    item = revision.item
    merged = type(item).objects.get(pk=item.pk)
    _apply(revision, merged, revision.changed_fields)
    if kind_of(merged) == 'video':
        # an admin's replacement on the live video isn't part of this proposal
        merged.pending_media_asset = None
        if 'media_asset' in revision.changed_fields and revision.media_asset_id:
            merged.media_asset = revision.media_asset
            merged.duration = revision.media_asset.duration
    return merged


def _apply(revision, item, changed):
    """Copy the changed values onto the item (not saved). Returns the fields set."""
    fields = editable_fields(item)
    updated = []
    for field in changed:
        attr = fields.get(field)
        if attr is None:
            continue
        if attr in RELATIONS:
            setattr(item, f'{field}_id', _proposed_value(revision, attr))
        else:
            setattr(item, field, getattr(revision, attr))
        updated.append(field)
        if field == 'source_url':
            item.provider = revision.provider
            item.external_id = revision.external_id
            updated += ['provider', 'external_id']
    return updated


def _lock(revision):
    return Revision.objects.select_for_update().get(pk=revision.pk)


def _record(revision, actor, action, note='', changed_fields=None, item=None):
    """History lives on the item, so its timeline shows its revisions too."""
    item = item or revision.item
    ContentActivity.record(
        item, actor, action,
        from_status=item.status, to_status=item.status,
        note=note, changed_fields=changed_fields if changed_fields is not None else revision.changed_fields,
        revision=revision,
    )


# ── the author ──

def save_revision(item, user, values):
    """
    Create the author's open revision on first save, or update it.
    `values`: validated live-field values (see the serializers).
    """
    denial = get_propose_denial(user, item)
    if denial:
        raise PermissionDenied(denial)

    try:
        with transaction.atomic():
            # lock the item: two first saves at once can't both create a revision
            item = type(item).objects.select_for_update().get(pk=item.pk)
            revision = item.revisions.select_for_update().filter(status__in=Revision.OPEN_STATUSES).first()
            if revision is None:
                revision = new_revision(item, user)

            fields = editable_fields(item)
            proposal_before = {attr: _proposed_value(revision, attr) for attr in fields.values()}
            proposal_before['media_asset'] = revision.media_asset_id
            for field, value in values.items():
                attr = fields.get(field)
                if attr is None:
                    continue
                setattr(revision, attr, value)
            if 'media_asset' in values and kind_of(item) == 'video':
                revision.media_asset = None   # the new file is dropped; cleanup_media removes it
            if 'source_url' in values:
                revision.provider = values.get('provider', revision.provider)
                revision.external_id = values.get('external_id', revision.external_id)

            revision.changed_fields = compute_changed_fields(revision, item, touched=values.keys())

            proposal_after = {attr: _proposed_value(revision, attr) for attr in fields.values()}
            proposal_after['media_asset'] = revision.media_asset_id
            edited_in_review = (
                not revision._state.adding
                and revision.status == Status.PENDING
                and proposal_after != proposal_before
            )
            if edited_in_review:
                revision.edited_after_submission_at = timezone.now()

            revision.save()

            if edited_in_review:
                _record(revision, user, Action.REVISION_EDITED, note='Changes edited after submission.', item=item)
    except IntegrityError:
        # the one-open-revision constraint: someone else's request just created it
        raise ValidationError({'detail': 'These changes were just saved elsewhere. Reload the page.'})

    return revision


def note_new_file(revision, user):
    """A new file was uploaded for this revision (called inside the upload's transaction)."""
    revision.changed_fields = compute_changed_fields(revision)
    if revision.status == Status.PENDING:
        revision.edited_after_submission_at = timezone.now()
        _record(revision, user, Action.REVISION_EDITED, note='Changes edited after submission: new video file.',
                changed_fields=['media_asset'])
    revision.save()


def submit(revision, user):
    from apps.notifications.services import notify_revision_submitted

    with transaction.atomic():
        revision = _lock(revision)
        if revision.author_id != user.id:
            raise PermissionDenied('Only the author can submit these changes.')
        if revision.status not in (Status.DRAFT, Status.CHANGES_REQUESTED):
            raise ValidationError({'detail': 'These changes are already in review.'})
        if revision.item.status not in REVISABLE_STATUSES:
            raise ValidationError({'detail': 'This content is no longer published or archived.'})

        revision.changed_fields = compute_changed_fields(revision)
        if not revision.changed_fields:
            raise ValidationError({'detail': 'There are no changes to submit.'})

        # the same checks as submitting the item, on what it would become.
        # A new file may still be processing: approval waits for it instead.
        errors = merged_item(revision).get_submission_errors()
        if revision.media_asset_id and revision.media_asset.status in PROCESSING_STATUSES:
            errors.pop('media_asset', None)
        if errors:
            raise ValidationError(errors)

        revision.status = Status.PENDING
        revision.submitted_at = timezone.now()
        revision.rejection_reason = ''
        revision.edited_after_submission_at = None
        revision.save()

        _record(revision, user, Action.REVISION_SUBMITTED)
        notify_revision_submitted(revision, user)
    return revision


def withdraw(revision, user):
    """Back to draft: the author keeps editing."""
    with transaction.atomic():
        revision = _lock(revision)
        if revision.author_id != user.id:
            raise PermissionDenied('Only the author can withdraw these changes.')
        if revision.status != Status.PENDING:
            raise ValidationError({'detail': 'Only changes in review can be withdrawn.'})

        revision.status = Status.DRAFT
        revision.submitted_at = None
        revision.edited_after_submission_at = None
        revision.save()
        _record(revision, user, Action.REVISION_WITHDRAWN)
    return revision


def discard(revision, user):
    """
    Close it for good. Its new video file is let go, so cleanup_media can
    remove it; the row stays for the history.
    """
    with transaction.atomic():
        revision = _lock(revision)
        if revision.author_id != user.id:
            raise PermissionDenied('Only the author can discard these changes.')
        if not revision.is_open:
            raise ValidationError({'detail': 'These changes are already closed.'})

        revision.status = Status.WITHDRAWN
        # let go of its files, so cleanup_media can remove them if nothing else uses them
        revision.media_asset = None
        revision.image = None
        revision.save()
        _record(revision, user, Action.REVISION_DISCARDED)
    return revision


# ── admins ──

def approve(revision, user):
    """
    Apply the changes to the live item, which keeps its status. A new video
    file goes in like an admin's replacement: published files first, then the
    old ones are removed.
    """
    from apps.media_assets.services import install_video_file
    from apps.notifications.services import notify_revision_reviewed

    if not is_admin(user):
        raise PermissionDenied('Only admins can approve changes.')

    with transaction.atomic():
        revision = _lock(revision)
        if revision.status != Status.PENDING:
            raise ValidationError({'detail': 'Only changes in review can be approved.'})

        item = type(revision.item).objects.select_for_update().get(pk=revision.item.pk)
        if item.status not in REVISABLE_STATUSES:
            raise ValidationError({'detail': 'This content is no longer published or archived.'})

        changed = compute_changed_fields(revision, item)
        new_file = revision.media_asset if 'media_asset' in changed else None
        if new_file is not None and new_file.status != Media_asset.Status.READY:
            raise ValidationError({'media_asset': (
                'The new video file is still processing. Approve once it is ready.'
                if new_file.status in PROCESSING_STATUSES
                else 'The new video file failed. The author needs to upload it again.'
            )})

        revision.changed_fields = changed
        errors = merged_item(revision).get_submission_errors('publishing')
        if errors:
            raise ValidationError(errors)

        update_fields = _apply(revision, item, changed)
        try:
            if new_file is not None:
                install_video_file(item, new_file, update_fields)
            elif update_fields:
                item.save(update_fields=[*update_fields, 'updated_at'])
        except ClientError:
            logger.exception('Could not install the approved video file for revision %s', revision.pk)
            raise ValidationError({'detail': "Couldn't update the public video files. Please try again."})

        revision.status = Status.APPROVED
        revision.reviewed_by = user
        revision.reviewed_at = timezone.now()
        revision.rejection_reason = ''
        # they're the live item's now: a closed revision holds no files
        revision.media_asset = None
        revision.image = None
        revision.save()

        setattr(revision, kind_of(item), item)   # the saved item, with its new title
        _record(revision, user, Action.REVISION_APPROVED, changed_fields=changed, item=item)
        notify_revision_reviewed(revision, user, 'approved')
    return revision


def _send_back_or_reject(revision, user, reason, outcome):
    """
    An admin's answer other than approve; a reason is required for both.
    changes_requested: back to the author, who edits and resubmits.
    rejected: closed for good; the live item stays as it is.
    """
    from apps.notifications.services import notify_revision_reviewed

    verb = 'request changes' if outcome == Status.CHANGES_REQUESTED else 'reject changes'
    if not is_admin(user):
        raise PermissionDenied(f'Only admins can {verb}.')
    reason = (reason or '').strip()
    if not reason:
        raise ValidationError({'reason': (
            'Tell the author what needs to change.' if outcome == Status.CHANGES_REQUESTED
            else 'A reason is required when rejecting changes.'
        )})

    with transaction.atomic():
        revision = _lock(revision)
        if revision.status != Status.PENDING:
            raise ValidationError({'detail': (
                'Only changes in review can be sent back.' if outcome == Status.CHANGES_REQUESTED
                else 'Only changes in review can be rejected.'
            )})

        revision.status = outcome
        revision.reviewed_by = user
        revision.reviewed_at = timezone.now()
        revision.rejection_reason = reason
        if outcome == Status.REJECTED:
            # closed: a closed revision holds no files, so cleanup_media can remove them
            revision.media_asset = None
            revision.image = None
        revision.save()

        action = Action.REVISION_CHANGES_REQUESTED if outcome == Status.CHANGES_REQUESTED else Action.REVISION_REJECTED
        _record(revision, user, action, note=reason)
        notify_revision_reviewed(revision, user, outcome)
    return revision


def request_changes(revision, user, reason):
    """Back to the author with a reason; they can edit and resubmit."""
    return _send_back_or_reject(revision, user, reason, Status.CHANGES_REQUESTED)


def reject(revision, user, reason):
    """Final: the changes are closed and the live item stays as it is."""
    return _send_back_or_reject(revision, user, reason, Status.REJECTED)


def get_item_revision(item, user):
    """The open revision this user may see, or 404."""
    revision = open_revision(item)
    if revision is None or not can_view(user, revision):
        raise NotFound('There are no open changes for this content.')
    return revision
