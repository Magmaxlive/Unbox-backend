"""
The admins' daily email: what's waiting for them. One email per admin,
only when something is waiting for THAT admin:
  - every admin: content pending review, and proposed changes to published content
  - super admins also: new contributor applications
Respects each admin's "email notifications" setting.
Schedule once a day (about 9:00 am New Zealand time).
"""

from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.accounts.emails import send_email
from apps.accounts.models import User

LIST_LIMIT = 5


def waiting(since, now):
    """'3 days', '5 hours', 'under an hour'"""
    seconds = (now - since).total_seconds()
    if seconds < 3600:
        return 'under an hour'
    hours = int(seconds // 3600)
    if hours < 24:
        return f'{hours} hour{"s" if hours != 1 else ""}'
    days = hours // 24
    return f'{days} day{"s" if days != 1 else ""}'


class Command(BaseCommand):
    help = "Email each admin a summary of what's waiting for them (only if something is)."

    def add_arguments(self, parser):
        parser.add_argument('--dry-run', action='store_true', help='Show who would be emailed, without sending.')

    def handle(self, *args, **options):
        from apps.blogs.models import Blog
        from apps.revisions.models import Revision
        from apps.videos.models import Video

        now = timezone.now()

        # ── content waiting for review (oldest first) ──
        def entry(title, kind, author, obj):
            return {'title': title, 'kind': kind, 'author': author.name, 'since': obj.submitted_at or obj.created_at}

        pending = sorted(
            [
                *[entry(i.title, 'blog', i.contributor, i) for i in Blog.objects.filter(status='pending').select_related('contributor')],
                *[entry(i.title, 'video', i.contributor, i) for i in Video.objects.filter(status='pending').select_related('contributor')],
                *[
                    entry(r.item.title, f'changes to a {r.kind}', r.author, r)
                    for r in Revision.objects.filter(status=Revision.Status.PENDING).select_related('author', 'blog', 'video')
                ],
            ],
            key=lambda entry: entry['since'],
        )
        review_count = len(pending)
        review_items = [
            {**{k: v for k, v in item.items() if k != 'since'}, 'waiting': waiting(item['since'], now)}
            for item in pending[:LIST_LIMIT]
        ]
        review_oldest = review_items[0]['waiting'] if review_items else ''

        # ── applications waiting (confirmed emails only, oldest first) ──
        applications = list(
            User.objects.filter(
                approval_status=User.ApprovalStatus.PENDING,
                email_verified=True,
            ).order_by('date_joined')
        )
        applicants = [
            {'name': user.name, 'waiting': waiting(user.date_joined, now)}
            for user in applications[:LIST_LIMIT]
        ]
        application_oldest = applicants[0]['waiting'] if applicants else ''

        admins = User.objects.filter(
            role=User.Role.ADMIN,
            is_active=True,
            approval_status=User.ApprovalStatus.APPROVED,
            admin_digest_emails=True,
        )

        sent = 0
        for admin in admins:
            # applications only for super admins
            application_count = len(applications) if admin.is_superuser else 0
            if not review_count and not application_count:
                continue   # nothing waiting for this admin today

            parts = []
            if review_count:
                parts.append(f'{review_count} to review')
            if application_count:
                parts.append(f'{application_count} new application{"s" if application_count != 1 else ""}')
            subject = f"Unbox: {', '.join(parts)}"

            if options['dry_run']:
                self.stdout.write(f'Would email {admin.email}: {subject}')
                sent += 1
                continue

            # outside a transaction, send_email sends straight away
            send_email(
                to=admin.email,
                subject=subject,
                template='admin_digest',
                context={
                    'name': admin.name,
                    'review_count': review_count,
                    'review_oldest': review_oldest,
                    'review_items': review_items,
                    'application_count': application_count,
                    'application_oldest': application_oldest,
                    'applicants': applicants if application_count else [],
                },
            )
            sent += 1

        verb = 'would be sent' if options['dry_run'] else 'sent'
        self.stdout.write(f'{sent} digest email(s) {verb}.')