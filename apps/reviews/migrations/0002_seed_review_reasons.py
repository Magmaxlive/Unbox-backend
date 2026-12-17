"""A few sensible starting templates. Admins edit, reorder or deactivate them in Settings."""

from django.db import migrations

DEFAULTS = [
    ('Video is too long', 'The video is longer than 60 seconds. Please trim it to 60 seconds or less and upload it again.'),
    ('Thumbnail is unclear', 'The thumbnail is unclear or low quality. Please choose a sharper image that shows what the video is about.'),
    ('Missing location or context', 'The description is missing the location or context. Please add where this was filmed and what viewers are seeing.'),
    ("Not about New Zealand", "This content isn't about New Zealand. Unbox only publishes content about places, people and experiences in New Zealand."),
    ('Sound or picture quality', 'The sound or picture quality makes it hard to follow. Please upload a clearer version.'),
]


def add_defaults(apps, schema_editor):
    Template = apps.get_model('reviews', 'ReviewReasonTemplate')
    if Template.objects.exists():
        return   # never duplicate on a database that already has some
    Template.objects.bulk_create([
        Template(title=title, text=text, order=position)
        for position, (title, text) in enumerate(DEFAULTS)
    ])


def remove_defaults(apps, schema_editor):
    # only the untouched defaults; anything admins added or changed stays
    Template = apps.get_model('reviews', 'ReviewReasonTemplate')
    for title, text in DEFAULTS:
        Template.objects.filter(title=title, text=text, created_by__isnull=True).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('reviews', '0001_review_reason_templates'),
    ]

    operations = [
        migrations.RunPython(add_defaults, remove_defaults),
    ]
