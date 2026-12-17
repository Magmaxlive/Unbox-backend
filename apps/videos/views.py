from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView
from apps.media_assets.models import Media_asset
from apps.moderation.rules import get_edit_denial
from rest_framework import generics,filters
from apps.core.pagination import StandardResultsPagination
from rest_framework.permissions import IsAuthenticated
from django_filters.rest_framework import DjangoFilterBackend
from apps.moderation.mixins import EditorialActivityMixin
from apps.moderation.permissions import EditorialContentPermission
from apps.moderation.views import EditorialActivityListView,EditorialTransitionView,EditorialBulkCategoryView,EditorialBulkDeleteView,EditorialBulkTransitionView
from .filters import VideoFilter
from .serializers import VideoSerializer
from .models import Video 
from apps.media_assets.services import refresh_video_processing
from apps.revisions.models import Revision


RELATED = ('contributor','category','thumbnail','media_asset','pending_media_asset')

def _refresh_processing(video):
    """
    Update processing uploads (throttled) before they're shown: the current
    file, and a replacement, which swaps in as soon as it's ready.
    """
    asset = video.media_asset
    if asset is not None:
        refresh_video_processing(asset)
        if asset.status == asset.Status.READY:
            video.duration = asset.duration

    pending = video.pending_media_asset
    if pending is not None and pending.status == pending.Status.PROCESSING:
        refresh_video_processing(pending)
        if pending.status != pending.Status.PROCESSING:
            # finished (swapped in) or failed: show what's in the database now
            video.refresh_from_db()

class VideoListCreateView(EditorialActivityMixin,generics.ListCreateAPIView):
    serializer_class = VideoSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = StandardResultsPagination
    filter_backends = [DjangoFilterBackend, filters.SearchFilter, filters.OrderingFilter]
    filterset_class = VideoFilter
    search_fields = ['title','contributor__name']
    ordering_fields = ['created_at', 'updated_at', 'published_at']

    def get_queryset(self):
        query = (
            Video.objects.visible_to(self.request.user).select_related(*RELATED)
            .prefetch_related(Revision.open_prefetch()).order_by('-created_at')
        )
        return query

    def paginate_queryset(self, queryset):
        page = super().paginate_queryset(queryset)
        for video in page or []:
            _refresh_processing(video)
        return page

class VideoDetailView(EditorialActivityMixin,generics.RetrieveUpdateDestroyAPIView):
    serializer_class = VideoSerializer
    lookup_field = 'id'
    permission_classes = [IsAuthenticated,EditorialContentPermission]

    def get_queryset(self):
        return Video.objects.visible_to(self.request.user).select_related(*RELATED).prefetch_related(Revision.open_prefetch())

    def get_object(self):
        video = super().get_object()
        if self.request.method == 'GET':
            _refresh_processing(video)
        return video

class VideoTransitionView(EditorialTransitionView):
    model = Video
    serializer_class = VideoSerializer

class VideoActivityView(EditorialActivityListView):
    model = Video

class VideoBulkTransitionView(EditorialBulkTransitionView):
    model = Video

class VideoBulkCategoryView(EditorialBulkCategoryView):
    model = Video

class VideoBulkDeleteView(EditorialBulkDeleteView):
    model = Video


class VideoDiscardPendingMediaView(APIView):
    """
    POST /api/v1/videos/<id>/pending-media/discard/
    Forget a replacement file that failed processing. The current file is
    untouched; the failed asset is no longer referenced, so cleanup_media
    removes it later. An unfinished upload is discarded with abort instead.
    Allowed for whoever may edit the video, and for the file's uploader.
    """

    permission_classes = [IsAuthenticated]

    def post(self, request, id):
        with transaction.atomic():
            video = get_object_or_404(
                Video.objects.visible_to(request.user).select_for_update(), pk=id,
            )
            pending = video.pending_media_asset

            if pending is None or pending.status != Media_asset.Status.FAILED:
                raise ValidationError({'detail': 'Only a new file that failed processing can be discarded.'})

            denial = get_edit_denial(request.user, video)
            if denial and pending.uploaded_by_id != request.user.id:
                raise PermissionDenied(denial)

            video.pending_media_asset = None
            video.save(update_fields=['pending_media_asset', 'updated_at'])

        video = Video.objects.select_related(*RELATED).get(pk=video.pk)
        return Response(VideoSerializer(video, context={'request': request}).data)
