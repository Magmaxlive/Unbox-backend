from django.db.models import Case, CharField, Count, Q, Value, When
from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView

from apps.accounts.permissions import IsAdminRole
from apps.core.pagination import StandardResultsPagination

TYPES = ('blog', 'video', 'revision')


class ReviewQueueView(APIView):
    """
    GET /api/v1/reviews/queue/?type=&search=&category_slug=&page=
    Everything waiting for an admin, oldest submission first: pending blogs and
    videos, and pending revisions (proposed changes to published or archived
    items; kind 'blog_revision' | 'video_revision').
    One UNION of (id, submitted_at, kind) rows is paged; then only that page
    is loaded in full. `counts` has the totals per type for these filters.
    """

    permission_classes = [IsAuthenticated, IsAdminRole]

    def get(self, request):
        # imported here: this cross-content view depends on all three apps
        from apps.blogs.models import Blog
        from apps.blogs.serializers import BlogSerializer
        from apps.revisions.models import Revision
        from apps.revisions.serializers import RevisionSerializer
        from apps.revisions.views import RELATED as REVISION_RELATED
        from apps.videos.models import Video
        from apps.videos.serializers import VideoSerializer

        search = request.query_params.get('search', '').strip()
        category_slug = request.query_params.get('category_slug', '').strip()
        only = request.query_params.get('type', '').strip()
        if only not in TYPES:
            only = ''

        def pending(model):
            queryset = model.objects.visible_to(request.user).filter(status='pending')
            if search:
                queryset = queryset.filter(Q(title__icontains=search) | Q(contributor__name__icontains=search))
            if category_slug:
                queryset = queryset.filter(category__slug=category_slug)
            return queryset

        def pending_revisions():
            queryset = Revision.objects.filter(status=Revision.Status.PENDING)
            if search:
                queryset = queryset.filter(
                    Q(title__icontains=search)
                    | Q(blog__title__icontains=search) | Q(video__title__icontains=search)
                    | Q(author__name__icontains=search)
                )
            if category_slug:
                queryset = queryset.filter(category__slug=category_slug)
            return queryset

        def rows(queryset, kind):
            return queryset.order_by().annotate(kind=kind).values('id', 'submitted_at', 'kind')

        sources = {
            'blog': (pending(Blog), Value('blog', output_field=CharField())),
            'video': (pending(Video), Value('video', output_field=CharField())),
            'revision': (pending_revisions(), Case(
                When(blog__isnull=False, then=Value('blog_revision')),
                default=Value('video_revision'),
                output_field=CharField(),
            )),
        }

        counts = {kind: queryset.count() for kind, (queryset, _) in sources.items()}
        counts['total'] = sum(counts.values())

        chosen = [rows(*sources[only])] if only else [rows(*source) for source in sources.values()]
        merged = chosen[0].union(*chosen[1:]) if len(chosen) > 1 else chosen[0]
        merged = merged.order_by('submitted_at', 'id')

        paginator = StandardResultsPagination()
        page = paginator.paginate_queryset(merged, request, view=self)

        # load only this page's items in full
        def ids(*kinds):
            return [row['id'] for row in page if row['kind'] in kinds]

        blogs = {
            blog.id: blog
            for blog in Blog.objects.filter(id__in=ids('blog'))
            .select_related('contributor', 'category', 'cover_image')
            .prefetch_related(Revision.open_prefetch())
        }
        videos = {
            video.id: video
            for video in Video.objects.filter(id__in=ids('video'))
            .select_related('contributor', 'category', 'thumbnail', 'media_asset')
            .prefetch_related(Revision.open_prefetch())
        }
        revisions = {
            revision.id: revision
            for revision in Revision.objects.filter(id__in=ids('blog_revision', 'video_revision'))
            .select_related(*REVISION_RELATED, 'video__media_asset', 'blog__cover_image', 'video__thumbnail')
        }

        context = {'request': request}
        results = []
        for row in page:
            kind, pk = row['kind'], row['id']
            if kind == 'blog' and pk in blogs:
                results.append({'kind': kind, 'item': BlogSerializer(blogs[pk], context=context).data})
            elif kind == 'video' and pk in videos:
                results.append({'kind': kind, 'item': VideoSerializer(videos[pk], context=context).data})
            elif pk in revisions:
                results.append({'kind': kind, 'item': RevisionSerializer(revisions[pk], context=context).data})

        response = paginator.get_paginated_response(results)
        response.data['counts'] = counts
        return response
