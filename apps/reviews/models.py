import uuid

from django.db import models


class ReviewReasonTemplate(models.Model):
    """
    A ready-made reason admins can pick when rejecting (or, later, requesting
    changes). It only fills the reason box: the text can still be edited, and
    the reason saved on the item is plain text, so editing or deleting a
    template never changes past decisions.
    """

    TITLE_MAX = 100
    TEXT_MAX = 2000

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    title = models.CharField(max_length=TITLE_MAX)
    text = models.TextField(max_length=TEXT_MAX)
    is_active = models.BooleanField(default=True)
    order = models.PositiveIntegerField(default=0)
    created_by = models.ForeignKey(
        'accounts.User', on_delete=models.SET_NULL, null=True, blank=True, related_name='review_reason_templates',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'review_reason_templates'
        ordering = ['order', 'created_at']

    def __str__(self):
        return self.title
