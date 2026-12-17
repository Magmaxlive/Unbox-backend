from django.db import transaction
from rest_framework import status
from rest_framework.exceptions import APIException
from .models import ContentActivity
from .rules import is_author

Action = ContentActivity.Action

"""
    Names of fields whose incoming value differs from the stored value.
    Run BEFORE serializer.save(). Related objects compare by primary key
    (Django model equality), and content is compared after sanitising
    because validate_content has already cleaned validated_data.
    """

class StatusChanged(APIException):
    """409: the item's status changed between loading and saving it."""
    status_code = status.HTTP_409_CONFLICT
    default_code = 'status_changed'


def get_changed_fields(instance,validated_data):
    return sorted(
        field for field, new_value in validated_data.items()
        if getattr(instance,field) != new_value 
    )

"""
    Adds activity logging to DRF generic views for editorial content.

    - create:  logs CREATED (author = current user)
    - update:  logs EDITED with changed_fields, only when the editor is
               not the author (authors' own edits are not logged)
    - destroy: logs DELETED before deleting, so the entry keeps the title
    """

class EditorialActivityMixin:
    def perform_create(self,serializer):
        user = self.request.user

        with transaction.atomic():
            instance = serializer.save(contributor = user)
            ContentActivity.record(
                instance,
                user,
                Action.CREATED,
                to_status=instance.status,
            )

    def perform_update(self,serializer):
        user = self.request.user
        changed_fields = get_changed_fields(serializer.instance, serializer.validated_data)

        with transaction.atomic():
            # Lock and re-read: an admin may have published or rejected the item
            # since this edit was checked. Saving the stale copy would put its
            # old status back, so refuse instead (perform_transition locks the same row).
            loaded = serializer.instance
            locked = type(loaded).objects.select_for_update().get(pk=loaded.pk)
            if locked.status != loaded.status:
                raise StatusChanged(
                    f"This {locked._meta.verbose_name} is now {locked.get_status_display().lower()}. "
                    "Reload the page to see the latest version."
                )
            serializer.instance = locked

            edited_in_review = bool(changed_fields) and bool(locked.mark_edited_after_submission(user))
            instance = serializer.save()

            if changed_fields and not is_author(user,instance):
                ContentActivity.record(
                    instance,user,Action.EDITED,changed_fields=changed_fields,
                )
                from apps.notifications.services import notify_edited
                notify_edited(instance, self.request.user, changed_fields)

            elif edited_in_review:
                # the author's own edits aren't logged, except while in review:
                # the reviewer needs to know what changed after submission
                ContentActivity.record(
                    instance, user, Action.EDITED,
                    from_status=instance.status, to_status=instance.status,
                    changed_fields=changed_fields,
                    note='Edited after submission.',
                )


    def perform_destroy(self,instance):
        user = self.request.user

        with transaction.atomic():
            ContentActivity.record(
                instance,
                user,
                Action.DELETED,
                from_status=instance.status
            )
            from apps.notifications.services import notify_deleted
            notify_deleted(
                author=instance.contributor,
                actor=self.request.user,
                kind_label=instance._meta.verbose_name,
                title=instance.title,
            )
            instance.delete()


