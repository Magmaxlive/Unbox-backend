from django.db import models
import uuid
from django.conf import settings

class Notification(models.Model):
    class Kind(models.TextChoices):
        PUBLISHED = 'published', 'Published'
        CHANGES_REQUESTED = 'changes_requested', 'Changes requested'
        REJECTED = 'rejected', 'Rejected'
        EDITED = 'edited', 'Edited by an admin'
        DELETED = 'deleted', 'Deleted by an admin'
        VIDEO_FAILED = 'video_failed', 'Video processing failed'
        SUBMITTED = 'submitted', 'Submitted for review'
        NEW_APPLICATION = 'new_application', 'New contributor application'
        IMAGE_REMOVED = 'image_removed', 'Image deleted'
        COMMENT = 'comment', 'New comment'

    id = models.UUIDField(primary_key=True,default=uuid.uuid4,editable=False)
    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='notifications'
    )
    kind = models.CharField(max_length=30,choices=Kind.choices)

    title = models.CharField(max_length=300)
    message = models.TextField(blank=True)
    link = models.CharField(max_length=300,blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['recipient','read_at','-created_at']),
        ]

    def __str__(self):
        return f'{self.recipient} . {self.title}'