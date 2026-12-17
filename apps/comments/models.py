import uuid
from datetime import timedelta

from django.db import models
from django.db.models import Q


class ReviewComment(models.Model):
    """
    A comment on a blog, a video or a revision (exactly one, as revisions link
    to their item). Admins write to the author or, with `internal`, to other
    admins only; authors reply. Never internal when written by a contributor.
    """

    BODY_MAX = 5000
    EDIT_WINDOW = timedelta(minutes=15)

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    blog = models.ForeignKey('blogs.Blog', on_delete=models.CASCADE, null=True, blank=True, related_name='comments')
    video = models.ForeignKey('videos.Video', on_delete=models.CASCADE, null=True, blank=True, related_name='comments')
    revision = models.ForeignKey('revisions.Revision', on_delete=models.CASCADE, null=True, blank=True, related_name='comments')
    # kept when the writer's account is removed ("a removed user")
    author = models.ForeignKey('accounts.User', on_delete=models.SET_NULL, null=True, related_name='review_comments')
    body = models.TextField(max_length=BODY_MAX)
    internal = models.BooleanField(default=False)   # admins only
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    edited_at = models.DateTimeField(null=True, blank=True)   # set when the body changes

    class Meta:
        db_table = 'review_comments'
        ordering = ['created_at']
        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(blog__isnull=False, video__isnull=True, revision__isnull=True)
                    | Q(blog__isnull=True, video__isnull=False, revision__isnull=True)
                    | Q(blog__isnull=True, video__isnull=True, revision__isnull=False)
                ),
                name='review_comment_exactly_one_target',
            ),
        ]

    def __str__(self):
        return self.body[:50]

    @property
    def target(self):
        return self.blog or self.video or self.revision

    @property
    def editable_until(self):
        return self.created_at + self.EDIT_WINDOW
