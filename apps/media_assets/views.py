from django.shortcuts import get_object_or_404
from rest_framework import status,filters,generics
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.exceptions import ValidationError
from django.conf import settings
from .services import delete_image, image_usage, open_revisions_using, refresh_video_processing


from rest_framework.views import APIView
from .services import (
    abort_video_upload,
    complete_video_upload,
    create_video_upload,
    sign_video_parts,
    video_part_count
)

from .models import Media_asset
from .serializers import ImageUploadRequestSerializer, MediaAssetSerializer,VideoCompleteSerializer,VideoUploadStartSerializer,VideoPartsSerializer
from .services import complete_image_upload, create_image_upload
from apps.core.pagination import StandardResultsPagination

class ImageUploadRequestView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self,request):
        serializer = ImageUploadRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        asset,presigned = create_image_upload(
            user= request.user,
            **serializer.validated_data,
        )

        return Response(
            {
                'asset' : MediaAssetSerializer(asset).data,
                'upload' : presigned,
            },
            status=status.HTTP_201_CREATED,
        )

class ImageUploadCompleteView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, id):
        asset = get_object_or_404(
            Media_asset,
            pk=id,
            uploaded_by=request.user,
            media_type=Media_asset.MediaType.IMAGE,
        )

        asset = complete_image_upload(asset)

        return Response(MediaAssetSerializer(asset).data)


def visible_media(user):
    queryset = Media_asset.objects.select_related('uploaded_by')

    if getattr(user,'role',None) == 'admin':
        return queryset
    return queryset.filter(uploaded_by=user)


class MediaAssetsListView(generics.ListAPIView):
    serializer_class = MediaAssetSerializer
    pagination_class = StandardResultsPagination
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend,filters.SearchFilter,filters.OrderingFilter]
    filterset_fields = ['media_type','status']
    search_fields = ['file_name','alt_text']
    ordering_fields = ['created_at','file_size']
    ordering = ['-created_at']

    def get_queryset(self):
        return visible_media(self.request.user)


class MediaAssetDetailView(generics.RetrieveUpdateDestroyAPIView):
    """
    GET / PATCH (alt text) / DELETE. Contributors reach only their own assets
    (visible_media), so they can delete their own images whatever uses them;
    admins can delete any image. Video files are refused: they're replaced.
    """
    serializer_class = MediaAssetSerializer
    permission_classes = [IsAuthenticated]
    lookup_field = 'id'
    http_method_names = ['get','patch','delete','head','options']

    def get_queryset(self):
        return visible_media(self.request.user)

    def get_object(self):
        asset = super().get_object()
        if self.request.method == 'GET':
            refresh_video_processing(asset)
        return asset

    def perform_destroy(self, instance):
        delete_image(instance, self.request.user)


class MediaAssetUsageView(APIView):
    """
    GET /api/v1/media/<id>/usage/  Where an image is used, for the delete
    confirmation. Items the user can't open (someone else's draft) are
    counted but not named.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request, id):
        asset = get_object_or_404(visible_media(request.user), pk=id)
        uses = image_usage(asset)

        # one query per kind: which of these items may this user open?
        visible = set()
        for model in {type(item) for item, _ in uses}:
            ids = [item.pk for item, _ in uses if type(item) is model]
            visible.update(model.objects.visible_to(request.user).filter(pk__in=ids).values_list('pk', flat=True))

        items = [
            {
                'kind': item._meta.verbose_name,   # 'blog' | 'video'
                'id': str(item.pk),
                'title': item.title,
                'status': item.status,
                'field': field,                    # 'cover_image' | 'thumbnail'
            }
            for item, field in uses if item.pk in visible
        ]

        # proposed changes waiting to use it: they fall back to the live image
        from apps.revisions.services import can_view
        revisions = list(open_revisions_using(asset))
        items += [
            {
                'kind': f'{revision.kind}_revision',   # 'blog_revision' | 'video_revision'
                'id': str(revision.pk),
                'title': revision.item.title,
                'status': revision.status,
                'field': 'cover_image' if revision.kind == 'blog' else 'thumbnail',
            }
            for revision in revisions if can_view(request.user, revision)
        ]

        total = len(uses) + len(revisions)
        return Response({
            'total': total,
            'published': sum(1 for item, _ in uses if item.status == 'published'),
            'items': items,
            'hidden_count': total - len(items),
        })


def _get_own_video_upload(request,id):
    """An in-progress video upload belonging to this user (404 otherwise)."""
    asset = get_object_or_404(
        Media_asset,
        pk = id,
        media_type = Media_asset.MediaType.VIDEO,
        uploaded_by=request.user
    )

    if asset.status != Media_asset.Status.UPLOADING or not asset.multipart_upload_id:
        raise ValidationError({'detail':'This upload is no longer in progress.'})
    return asset

class VideoUploadStartView(APIView):
    """POST /api/v1/media/video-uploads/"""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        serializer = VideoUploadStartSerializer(data=request.data, context={'request': request})
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        asset = create_video_upload(
            request.user,
            data['video'],
            data['file_name'],
            data['file_size'],
            data['mime_type'],
            revision=data.get('revision'),
        )

        return Response(
            {
                'asset': MediaAssetSerializer(asset, context={'request': request}).data,
                'part_size': settings.MEDIA_VIDEO_PART_SIZE,
                'part_count': video_part_count(asset.file_size),
            },
            status=status.HTTP_201_CREATED,
        )


class VideoUploadPartsView(APIView):
    """POST /api/v1/media/<id>/video/parts/"""

    permission_classes = [IsAuthenticated]

    def post(self, request, id):
        asset = _get_own_video_upload(request, id)

        serializer = VideoPartsSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        urls = sign_video_parts(asset, serializer.validated_data['part_numbers'])
        return Response({'urls': urls})


class VideoUploadCompleteView(APIView):
    """POST /api/v1/media/<id>/video/complete/"""

    permission_classes = [IsAuthenticated]

    def post(self, request, id):
        asset = _get_own_video_upload(request, id)

        serializer = VideoCompleteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        asset = complete_video_upload(asset, serializer.validated_data['parts'])
        return Response(MediaAssetSerializer(asset, context={'request': request}).data)


class VideoUploadAbortView(APIView):
    """POST /api/v1/media/<id>/video/abort/"""

    permission_classes = [IsAuthenticated]

    def post(self, request, id):
        asset = _get_own_video_upload(request, id)
        abort_video_upload(asset)
        return Response(status=status.HTTP_204_NO_CONTENT)