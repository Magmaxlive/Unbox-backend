from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.accounts.models import User


class Command(BaseCommand):
    help = 'Delete sign-ups whose email was never confirmed (default: older than 7 days).'

    def add_arguments(self, parser):
        parser.add_argument('--days', type=int, default=7)
        parser.add_argument('--dry-run', action='store_true')

    def handle(self, *args, **options):
        stale = User.objects.filter(
            approval_status=User.ApprovalStatus.PENDING,
            email_verified=False,
            date_joined__lt=timezone.now() - timedelta(days=options['days']),
        )
        count = stale.count()

        if options['dry_run']:
            self.stdout.write(f'{count} unconfirmed sign-up(s) would be deleted.')
            return

        stale.delete()
        self.stdout.write(f'{count} unconfirmed sign-up(s) deleted.')