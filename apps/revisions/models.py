"""
A revision: a contributor's proposed changes to their own published or
archived blog or video. The live item is untouched until an admin approves.
"""

import uuid

from django.db import models
from django.db.models import Q


class Revision(models.Model):
    class Status(models.TextChoices):
        DRAFT = 'draft', 'Draft'            # being edited
        PENDING = 'pending', 'In review'    # submitted
        CHANGES_REQUESTED = 'changes_requested', 'Needs changes'   # back with the author, still editable
        APPROVED = 'approved', 'Approved'   # applied to the live item (closed)
        REJECTED = 'rejected', 'Rejected'   # not accepted; the live item stays as it is (closed)
        WITHDRAWN = 'withdrawn', 'Discarded'     # the author discarded it (closed)

    # an item has at most one of these at a time (see the constraints below)
    OPEN_STATUSES = (Status.DRAFT, Status.PENDING, Status.CHANGES_REQUESTED)

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    # Exactly one is set (checked by the database). Real foreign keys, so
    # deleting the item deletes its revisions, and queries stay plain joins.
    blog = models.ForeignKey('blogs.Blog', on_delete=models.CASCADE, null=True, blank=True, related_name='revisions')
    video = models.ForeignKey('videos.Video', on_delete=models.CASCADE, null=True, blank=True, related_name='revisions')

    author = models.ForeignKey('accounts.User', on_delete=models.PROTECT, related_name='revisions')
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.DRAFT)

    # ── proposed values: a full copy of the editable fields; only the names in
    #    changed_fields differ from the live item and are applied on approval ──
    title = models.CharField(max_length=300, blank=True)
    description = models.TextField(blank=True)               # videos
    content = models.TextField(blank=True)                   # blogs (sanitised HTML)
    excerpt = models.CharField(max_length=300, blank=True)   # blogs
    category = models.ForeignKey(
        'categories.Category', on_delete=models.SET_NULL, null=True, blank=True, related_name='revisions',
    )
    # the cover image (blogs) or thumbnail (videos); deleting the image clears it
    image = models.ForeignKey(
        'media_assets.Media_asset', on_delete=models.SET_NULL, null=True, blank=True, related_name='revision_images',
    )
    # uploaded videos: a new file, processed as usual but never live before approval.
    # SET_NULL: cleanup_media skips files used by open revisions, and closed ones
    # must not keep old files from being cleaned up.
    media_asset = models.ForeignKey(
        'media_assets.Media_asset', on_delete=models.SET_NULL, null=True, blank=True, related_name='revisions',
    )
    # embedded videos: a new link (checked like any embed)
    source_url = models.URLField(max_length=1000, blank=True)
    provider = models.CharField(max_length=20, blank=True)
    external_id = models.CharField(max_length=100, blank=True)

    changed_fields = models.JSONField(default=list, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    edited_after_submission_at = models.DateTimeField(null=True, blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    reviewed_by = models.ForeignKey(
        'accounts.User', on_delete=models.SET_NULL, null=True, blank=True, related_name='reviewed_revisions',
    )
    rejection_reason = models.TextField(blank=True)

    class Meta:
        db_table = 'revisions'
        ordering = ['-created_at']
        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(blog__isnull=False, video__isnull=True)
                    | Q(blog__isnull=True, video__isnull=False)
                ),
                name='revision_exactly_one_item',
            ),
            # one open revision per item: partial unique indexes (PostgreSQL and SQLite)
            models.UniqueConstraint(
                fields=['blog'],
                condition=Q(status__in=['draft', 'pending', 'changes_requested']),
                name='one_open_revision_per_blog',
            ),
            models.UniqueConstraint(
                fields=['video'],
                condition=Q(status__in=['draft', 'pending', 'changes_requested']),
                name='one_open_revision_per_video',
            ),
        ]
        indexes = [models.Index(fields=['status', 'submitted_at'], name='revision_queue_idx')]

    def __str__(self):
        return f'Changes to {self.item}'

    @classmethod
    def open_prefetch(cls):
        """Prefetch(...) giving each blog/video `open_revisions` (one query per list)."""
        return models.Prefetch(
            'revisions', queryset=cls.objects.filter(status__in=cls.OPEN_STATUSES), to_attr='open_revisions',
        )

    @property
    def item(self):
        return self.blog if self.blog_id else self.video

    @property
    def kind(self):
        """'blog' or 'video'."""
        return 'blog' if self.blog_id else 'video'

    @property
    def is_open(self):
        return self.status in self.OPEN_STATUSES
