from django.db.models import Count, Min
from rest_framework import permissions
from rest_framework.response import Response
from rest_framework.views import APIView

STATUSES = ('draft', 'pending', 'published', 'changes_requested', 'rejected', 'archived')
ATTENTION_LIMIT = 6
REVIEW_LIMIT = 5


def status_counts(queryset):
    """{"total": n, "draft": n, "pending": n, ...} in one grouped query."""
    counts = dict.fromkeys(STATUSES, 0)
    for row in queryset.order_by().values('status').annotate(n=Count('pk')):
        counts[row['status']] = row['n']
    counts['total'] = sum(counts[status] for status in STATUSES)
    return counts


class DashboardSummaryView(APIView):
    """
    GET /api/v1/dashboard/summary/
    Everything the dashboard home needs, for this user's role, in one request.
    """

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        from apps.accounts.models import User
        from apps.blogs.models import Blog
        from apps.media_assets.models import Media_asset
        from apps.videos.models import Video

        user = request.user
        is_admin = user.role == User.Role.ADMIN

        blogs = Blog.objects.visible_to(user)
        videos = Video.objects.visible_to(user)

        data = {
            'counts': {
                'blogs': status_counts(blogs),
                'videos': status_counts(videos),
            },
            'attention': self.attention(user, Blog, Video, Media_asset),
        }

        if is_admin:
            data['review'] = self.review(Blog, Video)

        if user.is_superuser:
            applications = User.objects.filter(
                approval_status=User.ApprovalStatus.PENDING,
                email_verified=True,
            )
            data['applications'] = {
                'count': applications.count(),
                'oldest': applications.aggregate(oldest=Min('date_joined'))['oldest'],
            }

        return Response(data)

    # ── the user's own items that need something from them ──
    def attention(self, user, Blog, Video, Media_asset):
        def item(kind, obj, issue, reason=''):
            return {
                'kind': kind,
                'id': str(obj.pk),
                'title': obj.title,
                'issue': issue,          # changes_requested | upload_failed | draft
                'reason': reason,
                'updated_at': obj.updated_at,
            }

        mine_blogs = Blog.objects.filter(contributor=user)
        mine_videos = Video.objects.filter(contributor=user)

        # sent back to fix (a final rejection needs nothing from them, so it isn't here)
        sent_back = [
            *[item('blog', b, 'changes_requested', b.rejection_reason) for b in mine_blogs.filter(status='changes_requested')],
            *[item('video', v, 'changes_requested', v.rejection_reason) for v in mine_videos.filter(status='changes_requested')],
        ]
        failed = [
            item('video', v, 'upload_failed', v.media_asset.failure_reason)
            for v in mine_videos.filter(
                status__in=['draft', 'changes_requested'],
                media_asset__status=Media_asset.Status.FAILED,
            ).select_related('media_asset')
        ]
        drafts = [
            *[item('blog', b, 'draft') for b in mine_blogs.filter(status='draft')],
            *[item('video', v, 'draft') for v in mine_videos.filter(status='draft').exclude(
                media_asset__status=Media_asset.Status.FAILED,
            )],
        ]

        by_newest = lambda entry: entry['updated_at']
        ordered = (
            sorted(sent_back, key=by_newest, reverse=True)
            + sorted(failed, key=by_newest, reverse=True)
            + sorted(drafts, key=by_newest, reverse=True)
        )
        return ordered[:ATTENTION_LIMIT]

    # ── admins: the review queue at a glance ──
    def review(self, Blog, Video):
        from apps.revisions.models import Revision

        def entry(kind, obj, contributor, title=None):
            return {
                'kind': kind,              # blog | video | blog_revision | video_revision
                'id': str(obj.pk),
                'title': title or obj.title,
                'contributor_name': contributor.name,
                'submitted_at': obj.submitted_at or obj.created_at,
            }

        pending = [
            *[entry('blog', b, b.contributor) for b in Blog.objects.filter(status='pending').select_related('contributor')],
            *[entry('video', v, v.contributor) for v in Video.objects.filter(status='pending').select_related('contributor')],
            *[
                entry(f'{r.kind}_revision', r, r.author, r.item.title)
                for r in Revision.objects.filter(status=Revision.Status.PENDING).select_related('author', 'blog', 'video')
            ],
        ]
        pending.sort(key=lambda entry: entry['submitted_at'])

        return {
            'count': len(pending),
            'revision_count': sum(1 for entry in pending if entry['kind'].endswith('_revision')),
            'oldest': pending[0]['submitted_at'] if pending else None,
            'items': pending[:REVIEW_LIMIT],
        }