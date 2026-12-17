# A revision sent back used to be "rejected" and stayed open for the author to
# fix. That is now "changes_requested"; "rejected" closes a revision for good.
# Its own migration (own transaction): PostgreSQL can refuse to build an index
# in the same transaction as row updates on that table.

from django.db import migrations


def forwards(apps, schema_editor):
    apps.get_model('revisions', 'Revision').objects.filter(status='rejected').update(status='changes_requested')


def backwards(apps, schema_editor):
    apps.get_model('revisions', 'Revision').objects.filter(status='changes_requested').update(status='rejected')


class Migration(migrations.Migration):

    dependencies = [
        ('revisions', '0002_changes_requested'),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
