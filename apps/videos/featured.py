"""
Featured videos: the admin-chosen videos the public home page shows first.

  GET    /api/v1/videos/featured/            the list (expired ones too, marked) and
                                             the 4 the home page shows right now
  POST   /api/v1/videos/featured/reorder/    {"ids": [...every featured id, in order]}
  POST   /api/v1/videos/<id>/feature/        {"featured_until": null | ISO time}  add (or update)
  PATCH  /api/v1/videos/<id>/feature/        {"featured_until": ...}  change the end date
  DELETE /api/v1/videos/<id>/feature/        remove

Admins only. Every change revalidates the public site's "home" tag. Changes
use update(), so the general "a published video changed" signal (which
revalidates far more) doesn't fire for them.
"""

from django.db import transaction
from django.db.models import Max, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.permissions import IsAdminRole
from apps.media_assets.serializers import MediaImageSummarySerializer
from apps.public.revalidate import revalidate_public_site

from .models import Video

HOME_COUNT = 4
HOME_TAGS = ['home']


def active_featured(now=None):
    """Published, featured and not expired, in their order."""
    now = now or timezone.now()
    return (
        Video.objects.filter(status=Video.Status.PUBLISHED, is_featured=True)
        .filter(Q(featured_until__isnull=True) | Q(featured_until__gt=now))
        .order_by('featured_order', 'pk')
    )


def home_videos(queryset=None, count=HOME_COUNT):
    """
    What the home page shows: the active featured videos in order, then the
    latest published ones to make up `count`, without duplicates.
    `queryset`: published videos with whatever select_related the caller needs.
    """
    base = queryset if queryset is not None else Video.objects.filter(status=Video.Status.PUBLISHED)
    featured_ids = list(active_featured().values_list('pk', flat=True)[:count])
    featured = {video.pk: video for video in base.filter(pk__in=featured_ids)}
    chosen = [featured[pk] for pk in featured_ids if pk in featured]
    if len(chosen) < count:
        chosen += list(base.exclude(pk__in=featured_ids).order_by('-published_at')[:count - len(chosen)])
    return chosen


def _revalidate_home():
    transaction.on_commit(lambda: revalidate_public_site(HOME_TAGS))


def _check_until(value):
    if value is not None and value <= timezone.now():
        raise ValidationError({'featured_until': 'Pick a time in the future, or leave it empty.'})
    return value


class FeatureInputSerializer(serializers.Serializer):
    featured_until = serializers.DateTimeField(required=False, allow_null=True)


class ReorderSerializer(serializers.Serializer):
    ids = serializers.ListField(child=serializers.UUIDField(), allow_empty=False)


class FeaturedVideoSerializer(serializers.ModelSerializer):
    thumbnail = MediaImageSummarySerializer(read_only=True)
    contributor_name = serializers.CharField(source='contributor.name', read_only=True)
    is_expired = serializers.SerializerMethodField()

    class Meta:
        model = Video
        fields = [
            'id', 'title', 'slug', 'status', 'contributor_name', 'thumbnail', 'published_at',
            'is_featured', 'featured_order', 'featured_until', 'is_expired',
        ]

    def get_is_expired(self, obj):
        return bool(obj.is_featured and obj.featured_until and obj.featured_until <= timezone.now())


def featured_state(request):
    queryset = Video.objects.select_related('thumbnail', 'contributor')
    featured = queryset.filter(status=Video.Status.PUBLISHED, is_featured=True).order_by('featured_order', 'pk')
    home = home_videos(queryset.filter(status=Video.Status.PUBLISHED))
    context = {'request': request}
    return {
        'featured': FeaturedVideoSerializer(featured, many=True, context=context).data,
        # exactly what the home page shows now (featured first, then the latest)
        'home': FeaturedVideoSerializer(home, many=True, context=context).data,
        'home_count': HOME_COUNT,
    }


class FeaturedListView(APIView):
    permission_classes = [IsAuthenticated, IsAdminRole]

    def get(self, request):
        return Response(featured_state(request))


class FeaturedReorderView(APIView):
    permission_classes = [IsAuthenticated, IsAdminRole]

    def post(self, request):
        serializer = ReorderSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        ids = serializer.validated_data['ids']

        with transaction.atomic():
            current = set(
                Video.objects.select_for_update()
                .filter(status=Video.Status.PUBLISHED, is_featured=True)
                .values_list('pk', flat=True)
            )
            if len(set(ids)) != len(ids) or set(ids) != current:
                raise ValidationError({'ids': 'The featured list has changed. Reload the page and try again.'})
            for position, pk in enumerate(ids):
                Video.objects.filter(pk=pk).update(featured_order=position)
            _revalidate_home()
        return Response(featured_state(request))


class FeatureVideoView(APIView):
    permission_classes = [IsAuthenticated, IsAdminRole]

    def locked_video(self, id):
        return get_object_or_404(Video.objects.select_for_update(), pk=id)

    def post(self, request, id):
        serializer = FeatureInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        until = _check_until(serializer.validated_data.get('featured_until'))

        with transaction.atomic():
            video = self.locked_video(id)
            if video.status != Video.Status.PUBLISHED:
                raise ValidationError({'detail': 'Only published videos can be featured.'})

            fields = {'featured_until': until}
            if not video.is_featured:
                # new ones go to the end of the list
                last = Video.objects.filter(is_featured=True).aggregate(last=Max('featured_order'))['last']
                fields.update(is_featured=True, featured_order=0 if last is None else last + 1)
            Video.objects.filter(pk=video.pk).update(**fields)
            _revalidate_home()
        return Response(featured_state(request), status=status.HTTP_200_OK)

    def patch(self, request, id):
        serializer = FeatureInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        if 'featured_until' not in serializer.validated_data:
            raise ValidationError({'featured_until': 'Send an end date, or null for none.'})
        until = _check_until(serializer.validated_data['featured_until'])

        with transaction.atomic():
            video = self.locked_video(id)
            if not video.is_featured:
                raise ValidationError({'detail': 'This video is not featured.'})
            Video.objects.filter(pk=video.pk).update(featured_until=until)
            _revalidate_home()
        return Response(featured_state(request))

    def delete(self, request, id):
        with transaction.atomic():
            video = self.locked_video(id)
            if video.is_featured:
                Video.objects.filter(pk=video.pk).update(is_featured=False, featured_order=0, featured_until=None)
                _revalidate_home()
        return Response(featured_state(request))
