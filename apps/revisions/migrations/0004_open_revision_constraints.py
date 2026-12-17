# One open revision per item again, with changes_requested as the open "sent back" status.

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('revisions', '0003_open_rejected_to_changes_requested'),
    ]

    operations = [
        migrations.AddConstraint(
            model_name='revision',
            constraint=models.UniqueConstraint(condition=models.Q(('status__in', ['draft', 'pending', 'changes_requested'])), fields=('blog',), name='one_open_revision_per_blog'),
        ),
        migrations.AddConstraint(
            model_name='revision',
            constraint=models.UniqueConstraint(condition=models.Q(('status__in', ['draft', 'pending', 'changes_requested'])), fields=('video',), name='one_open_revision_per_video'),
        ),
    ]
