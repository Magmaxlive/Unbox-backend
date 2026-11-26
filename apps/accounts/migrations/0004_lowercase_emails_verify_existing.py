from django.db import migrations


def lowercase_emails_and_verify_existing(apps, schema_editor):
    User = apps.get_model('accounts', 'User')
    for user in User.objects.all():
        user.email = user.email.lower()
        user.email_verified = True     # existing accounts were created by the team
        user.save(update_fields=['email', 'email_verified'])


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0003_alter_user_options_user_about_and_more'),
    ]

    operations = [
        migrations.RunPython(lowercase_emails_and_verify_existing, migrations.RunPython.noop),
    ]