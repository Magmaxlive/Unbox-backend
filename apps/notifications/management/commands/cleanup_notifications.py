from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db.models import Q
from django.utils import timezone

from apps.notifications.models import Notification


class Command(BaseCommand):
    help = 'Delete read notifications older than 90 days, and any older than 180 days.'

    def handle(self, *args, **options):
        now = timezone.now()
        old = Notification.objects.filter(
            Q(read_at__isnull=False, created_at__lt=now - timedelta(days=90))
            | Q(created_at__lt=now - timedelta(days=180))
        )
        deleted, _ = old.delete()
        self.stdout.write(f'{deleted} old notification(s) deleted.')