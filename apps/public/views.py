from django.shortcuts import render
from django.db.models import Count,Q
from django.shortcuts import get_object_or_404
from rest_framework import generics
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.blogs.models import Blog
from apps.videos.models import Video
from apps.videos.featured import home_videos
from apps.categories.models import Category
from apps.core.pagination import StandardResultsPagination

from .serializers import *
from .throttles import PublicRateThrottle

RELATED_LIMIT = 6

def published_videos():
    return (
        Video.objects.filter(status='published')
        .select_related('contributor','category','thumbnail','media_asset')
        .order_by('-published_at')
    )

def published_blogs():
    return(
        Blog.objects.filter(status='published')
        .select_related('contributor','category','cover_image')
        .order_by('-published_at')
    )

def categories_with_counts():
    """Every active category, with its published video/blog counts (may be 0)."""
    return(
        Category.objects.filter(is_active=True)
        .annotate(
            video_count=Count('videos', filter=Q(videos__status='published'), distinct=True),
            blog_count=Count('blogs', filter=Q(blogs__status='published'), distinct=True),
        ).order_by('name')
    )

def categories_with_content():
    """Only categories that have something published; used for the sitemap."""
    return categories_with_counts().filter(Q(video_count__gt=0) | Q(blog_count__gt=0))

class PublicCacheMixin:
    """
    Successful responses may be cached briefly by browsers and the CDN;
    errors (404, 429, ...) never are, so a passing problem isn't served for a minute.
    """
    SUCCESS_CACHE_CONTROL = 'public, max-age=60'

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        response['Cache-Control'] = self.SUCCESS_CACHE_CONTROL if response.status_code == 200 else 'no-store'
        return response


class PublicView(PublicCacheMixin, APIView):
    """Base: no auth, no cookies, no CSRF; rate-limited; briefly cacheable."""
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [PublicRateThrottle]

class PublicListView(PublicCacheMixin, generics.ListAPIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [PublicRateThrottle]
    pagination_class = StandardResultsPagination

    def filter_by_category(self,queryset):
        slug = self.request.query_params.get('category')
        return queryset.filter(category__slug=slug) if slug else queryset


class HomeView(PublicView):
    """GET /api/v1/public/home/  Everything the home page needs, in one request."""

    def get(self,request):
        context = {'request':request}
        return Response({
            'latest_videos':PublicVideoListSerializer(published_videos()[:4],many=True, context=context).data,
            # the home page's videos: featured first (in order), then the latest; always up to 4
            'featured_videos':PublicVideoListSerializer(home_videos(published_videos()),many=True, context=context).data,
            'latest_blogs':PublicBlogListSerializer(published_blogs()[:4],many=True,context=context).data,
            'categories':PublicCategoryWithCountSerializer(categories_with_counts(),many=True).data,
        })

class VideoListView(PublicListView):
   """GET /api/v1/public/videos/?category=<slug>&page="""
   serializer_class = PublicVideoListSerializer

   def get_queryset(self):
       return self.filter_by_category(published_videos()) 


class VideoDetailView(PublicView):
    """GET /api/v1/public/videos/<slug>/  The video, its player, and related videos."""

    def get(self,request,slug):
        video = get_object_or_404(published_videos(),slug=slug)
        related = published_videos().filter(category=video.category).exclude(pk=video.pk)[:RELATED_LIMIT]
        return Response({
            'video':PublicVideoDetailSerializer(video,context={'request':request}).data,
            'related':PublicVideoListSerializer(related,many=True,context={'request':request}).data,
        })


class BlogListView(PublicListView):
    """GET /api/v1/public/blogs/?category=<slug>&page="""
    serializer_class = PublicBlogListSerializer

    def get_queryset(self):
        return self.filter_by_category(published_blogs())


class BlogDetailsView(PublicView):
    """GET /api/v1/public/blogs/<slug>/  The article and related articles."""

    def get(self,request,slug):
        blog = get_object_or_404(published_blogs(),slug=slug)
        related = published_blogs().filter(category=blog.category).exclude(pk=blog.pk)[:RELATED_LIMIT]

        return Response({
            'blog' : PublicBlogDetailSerializer(blog,context={'request':request}).data,
            'related' : PublicBlogListSerializer(related,many=True,context={'request':request}).data,
        })


class CategoryListView(PublicView):
    """GET /api/v1/public/categories/  Active categories with published content."""

    def get(self,request):
        return Response(PublicCategoryWithCountSerializer(categories_with_counts(),many=True).data)


class CategoryDetailView(PublicView):
    """GET /api/v1/public/categories/<slug>/"""

    def get(self,request,slug):
        category = get_object_or_404(categories_with_counts(),slug=slug)
        return Response(PublicCategoryWithCountSerializer(category).data)


class SitemapView(PublicView):
    """GET /api/v1/public/sitemap/  Everything published, for sitemap.xml."""

    def get(self,request):
        return Response({
            'videos':list(published_videos().values('slug','updated_at')),
            'blogs':list(published_blogs().values('slug','updated_at')),
            'categories':list(categories_with_content().values('slug')),
        })