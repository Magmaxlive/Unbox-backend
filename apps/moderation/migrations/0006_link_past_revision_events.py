# Revision events logged before 0005 don't say which revision they belong to.
# An item has at most one open revision at a time, so the revision whose open
# period contains the event is the one: from its creation to when it closed
# (reviewed, or discarded). Events that match none stay unlinked and still
# show in the item's history. Going back leaves the links (harmless).

from datetime import timedelta

from django.db import migrations

SLACK = timedelta(seconds=2)
CLOSED = ('approved', 'rejected', 'withdrawn')


def link(apps, schema_editor):
    Activity = apps.get_model('moderation', 'ContentActivity')
    Revision = apps.get_model('revisions', 'Revision')
    ContentType = apps.get_model('contenttypes', 'ContentType')

    for revision in Revision.objects.all().iterator():
        app_label, model_name = ('blogs', 'blog') if revision.blog_id else ('videos', 'video')
        item_id = revision.blog_id or revision.video_id
        content_type = ContentType.objects.filter(app_label=app_label, model=model_name).first()
        if content_type is None:
            continue

        start = revision.created_at - SLACK
        if revision.status in CLOSED:
            end = (revision.reviewed_at or revision.updated_at) + SLACK
        else:
            end = None

        events = Activity.objects.filter(
            content_type=content_type, object_id=item_id, revision__isnull=True,
            action__startswith='revision_', created_at__gte=start,
        )
        if end is not None:
            events = events.filter(created_at__lte=end)
        events.update(revision=revision)


class Migration(migrations.Migration):

    dependencies = [
        ('moderation', '0005_activity_revision'),
        ('revisions', '0004_open_revision_constraints'),
        ('contenttypes', '0002_remove_content_type_name'),
    ]

    operations = [
        migrations.RunPython(link, migrations.RunPython.noop),
    ]
