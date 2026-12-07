from django.db.models import Count, Min
from rest_framework import permissions
from rest_framework.response import Response
from rest_framework.views import APIView

STATUSES = ('draft', 'pending', 'published', 'rejected', 'archived')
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
                'issue': issue,          # rejected | upload_failed | draft
                'reason': reason,
                'updated_at': obj.updated_at,
            }

        mine_blogs = Blog.objects.filter(contributor=user)
        mine_videos = Video.objects.filter(contributor=user)

        rejected = [
            *[item('blog', b, 'rejected', b.rejection_reason) for b in mine_blogs.filter(status='rejected')],
            *[item('video', v, 'rejected', v.rejection_reason) for v in mine_videos.filter(status='rejected')],
        ]
        failed = [
            item('video', v, 'upload_failed', v.media_asset.failure_reason)
            for v in mine_videos.filter(
                status__in=['draft', 'rejected'],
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
            sorted(rejected, key=by_newest, reverse=True)
            + sorted(failed, key=by_newest, reverse=True)
            + sorted(drafts, key=by_newest, reverse=True)
        )
        return ordered[:ATTENTION_LIMIT]

    # ── admins: the review queue at a glance ──
    def review(self, Blog, Video):
        pending = [
            *[('blog', b) for b in Blog.objects.filter(status='pending').select_related('contributor')],
            *[('video', v) for v in Video.objects.filter(status='pending').select_related('contributor')],
        ]
        pending.sort(key=lambda pair: pair[1].submitted_at or pair[1].created_at)

        return {
            'count': len(pending),
            'oldest': (pending[0][1].submitted_at or pending[0][1].created_at) if pending else None,
            'items': [
                {
                    'kind': kind,
                    'id': str(obj.pk),
                    'title': obj.title,
                    'contributor_name': obj.contributor.name,
                    'submitted_at': obj.submitted_at or obj.created_at,
                }
                for kind, obj in pending[:REVIEW_LIMIT]
            ],
        }