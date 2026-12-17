"""
Creating notifications. Everything here runs AFTER the current transaction
commits, so a rolled-back action never leaves a notification behind.
People are never notified about their own actions.
"""

from django.db import transaction
from .models import Notification

from django.conf import settings

Kind = Notification.Kind

# these also send an email (if the person has notification emails on)
EMAIL_KINDS = {Kind.PUBLISHED, Kind.CHANGES_REQUESTED, Kind.REJECTED, Kind.DELETED, Kind.VIDEO_FAILED, Kind.COMMENT}

TITLE_MAX=300

def _short(text,limit=80):
    return text if len(text) <= limit else text[:limit - 1].rstrip() + '…'

def _content_kind(content):
    return content._meta.verbose_name

def _content_link(content):
    return f'/{content._meta.verbose_name_plural}?view={content.pk}' 


def _create_and_email(recipient, kind, title, message, link, email=True):
    Notification.objects.create(
        recipient=recipient,
        kind=kind,
        title=title[:TITLE_MAX],
        message=message,
        link=link,
    )

    if email and kind in EMAIL_KINDS and recipient.email_notifications and recipient.is_active:
        from apps.accounts.emails import send_email   # local: avoid import cycles

        send_email(
            to=recipient.email,
            subject=title[:TITLE_MAX],
            template='notification',
            context={
                'name': recipient.name,
                'title': title,
                'message': message,
                'link': f'{settings.DASHBOARD_URL}{link}' if link else '',
            },
        )


def notify(recipient, kind, title, message='', link='', actor=None, email=True):
    """Queue one notification (plus its email for key events, unless email=False).
    Skipped if the recipient did it themselves. Runs after commit."""
    if recipient is None or (actor is not None and recipient.pk == actor.pk):
        return
    transaction.on_commit(lambda: _create_and_email(recipient, kind, title, message, link, email))

# ── editorial events ──

TRANSITION_NOTICES = {
    'publish': (Kind.PUBLISHED, 'Your {kind} "{title}" was published', ''),
    # message = the reason
    'request_changes': (Kind.CHANGES_REQUESTED, 'Your {kind} "{title}" needs changes', None),
    'reject': (Kind.REJECTED, 'Your {kind} "{title}" wasn\'t accepted', None),
}

def notify_admins(kind, title, message='', link='', actor=None):
    """Every active, approved admin (except whoever did it)."""
    from apps.accounts.models import User   # local: avoid import cycles

    admins = User.objects.filter(
        role=User.Role.ADMIN,
        is_active=True,
        approval_status=User.ApprovalStatus.APPROVED,
    )
    for admin in admins:
        notify(admin, kind, title, message, link, actor=actor)


def notify_transition(content,actor,transition,reason=''):
    if transition == 'submit':
        notify_admins(
            kind=Kind.SUBMITTED,
            title=f'New {_content_kind(content)} to review: "{_short(content.title)}"',
            message=f'Submitted by {content.contributor.name}.',
            # the Review page, with this item's preview open
            link=f'/admin/review?view={_content_kind(content)}:{content.pk}',
            actor=actor,
        )
        return
    if transition not in TRANSITION_NOTICES:
        return
    kind,title,message = TRANSITION_NOTICES[transition]
    notify(
        recipient=content.contributor,
        kind=kind,
        title=title.format(kind=_content_kind(content), title=_short(content.title)),
        message=reason if message is None else message,
        link=_content_link(content),
        actor=actor,
    )

FIELD_LABELS = {
    'title': 'title', 'content': 'content', 'excerpt': 'excerpt', 'category': 'category',
    'cover_image': 'cover image', 'description': 'description', 'thumbnail': 'thumbnail',
    'source_url': 'video link', 'media_asset': 'video file',
}

def notify_edited(content, actor, changed_fields=()):
    changed = [FIELD_LABELS.get(field, field) for field in changed_fields if field in FIELD_LABELS]
    notify(
        recipient=content.contributor,
        kind=Kind.EDITED,
        title=f'An admin made changes to "{_short(content.title)}"',
        message=f"Changed: {', '.join(changed)}." if changed else '',
        link=_content_link(content),
        actor=actor,
    )


def notify_deleted(author, actor, kind_label, title, email=True):
    """Called with plain values: the content is gone by the time this runs."""
    notify(
        recipient=author,
        kind=Kind.DELETED,
        title=f'Your {kind_label} "{_short(title)}" was removed',
        actor=actor,
        email=email,
    )

def notify_video_failed(video, reason, recipient=None, replacement=False):
    """
    A video file couldn't be processed. By default the video's contributor is told.
    replacement=True: a new file for a video that already has one; the current
    file stays, so say so (and pass recipient=the uploader, who may be an admin).
    """
    if replacement:
        title = f'The new file for "{_short(video.title)}" couldn\'t be processed'
        message = f'{reason} The current video is still in place.'
    else:
        title = f'Your video "{_short(video.title)}" couldn\'t be processed'
        message = reason

    notify(
        recipient=recipient or video.contributor,
        kind=Kind.VIDEO_FAILED,
        title=title,
        message=message,
        link=f'/videos/{video.pk}/edit',
    )



def notify_image_removed(content, actor):
    """
    The image on this item was deleted from the media library (in-app only).
    Links to the edit form when the author can add a new image there now,
    otherwise to the item itself.
    """
    from apps.moderation.rules import get_edit_denial   # local: avoid import cycles

    author = content.contributor
    can_edit = get_edit_denial(author, content) is None
    notify(
        recipient=author,
        kind=Kind.IMAGE_REMOVED,
        title=f'The image for "{_short(content.title)}" was deleted',
        message='Add a new one.',
        link=f'/{content._meta.verbose_name_plural}/{content.pk}/edit' if can_edit else _content_link(content),
        actor=actor,
        email=False,
    )


# ── revisions: proposed changes to published or archived content ──

def notify_revision_submitted(revision, actor):
    item = revision.item
    notify_admins(
        kind=Kind.SUBMITTED,
        title=f'Changes to review: "{_short(item.title)}"',
        message=f'Submitted by {revision.author.name}.',
        link=f'/admin/review?view=revision:{revision.pk}',
        actor=actor,
    )


def notify_revision_reviewed(revision, actor, outcome):
    """
    Tell the author (in-app, plus email if they have it on).
    outcome: 'approved' | 'changes_requested' (edit and resubmit) | 'rejected' (closed).
    """
    item = revision.item
    name = _short(item.title)
    plural = item._meta.verbose_name_plural
    edit_link = f'/{plural}/{item.pk}/edit'

    if outcome == 'approved':
        done = 'were published' if item.status == item.Status.PUBLISHED else 'were approved'
        kind, title, message, link = Kind.PUBLISHED, f'Your changes to "{name}" {done}', '', edit_link
    elif outcome == 'changes_requested':
        kind, title, message, link = (
            Kind.CHANGES_REQUESTED, f'Your changes to "{name}" need changes', revision.rejection_reason, edit_link,
        )
    else:
        # closed: the live item is unchanged, so show it rather than the edit form
        kind, title, message, link = (
            Kind.REJECTED, f'Your changes to "{name}" weren\'t accepted', revision.rejection_reason, _content_link(item),
        )

    notify(recipient=revision.author, kind=kind, title=title, message=message, link=link, actor=actor)


# ── review comments ──

def notify_comment(comment, target):
    """
    An admin's comment (not an internal note) tells the author: in-app, plus
    email if they have it on. The author's reply tells the admins who have
    commented there (in-app only, to keep their inbox quiet).
    """
    from apps.accounts.models import User   # local: avoid import cycles
    from apps.revisions.models import Revision

    if comment.internal:
        return

    is_revision = isinstance(target, Revision)
    item = target.item if is_revision else target
    noun = _content_kind(item)
    name = _short(item.title)
    plural = item._meta.verbose_name_plural
    author_id = target.author_id if is_revision else target.contributor_id
    writer = comment.author
    excerpt = _short(comment.body, 200)

    if writer.pk != author_id:
        # an admin wrote to the author
        notify(
            recipient=User.objects.get(pk=author_id),
            kind=Kind.COMMENT,
            title=f'New comment on your {"changes to " if is_revision else ""}{noun} "{name}"',
            message=f'{writer.name}: {excerpt}',
            link=f'/{plural}/{item.pk}/edit' if is_revision else _content_link(item),
            actor=writer,
        )
        return

    # the author replied: the admins in the conversation
    field = 'revision' if is_revision else item._meta.model_name
    admins = User.objects.filter(
        role=User.Role.ADMIN,
        is_active=True,
        approval_status=User.ApprovalStatus.APPROVED,
        review_comments__in=type(comment).objects.filter(**{field: target}),
    ).exclude(pk=writer.pk).distinct()
    for admin in admins:
        notify(
            recipient=admin,
            kind=Kind.COMMENT,
            title=f'{writer.name} replied on "{name}"',
            message=excerpt,
            link=f'/admin/review?view=revision:{target.pk}' if is_revision else _content_link(item),
            actor=writer,
            email=False,
        )
