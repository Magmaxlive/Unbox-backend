from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.media_assets.services import refresh_video_processing

from . import services
from .models import Revision
from .serializers import RevisionSerializer, input_serializer_for

RELATED = ('author', 'reviewed_by', 'category', 'image', 'media_asset', 'blog__contributor', 'video__contributor')


def _respond(revision, request, status_code=status.HTTP_200_OK):
    revision = Revision.objects.select_related(*RELATED).get(pk=revision.pk)
    return Response(RevisionSerializer(revision, context={'request': request}).data, status=status_code)


def _refresh_file(revision):
    """A proposed video file still processing: check on it (throttled), like the live file."""
    asset = revision.media_asset
    if asset is not None and asset.status == asset.Status.PROCESSING:
        refresh_video_processing(asset)


class ItemRevisionView(APIView):
    """
    /api/v1/<blogs|videos>/<id>/revision/
      GET     the open revision (the author's; admins once it's submitted)
      PUT     the author saves changes (the revision is created on first save)
      DELETE  the author discards it
    """

    permission_classes = [IsAuthenticated]
    model = None

    def get_item(self):
        return get_object_or_404(self.model.objects.visible_to(self.request.user), pk=self.kwargs['id'])

    def get(self, request, id):
        revision = services.get_item_revision(self.get_item(), request.user)
        _refresh_file(revision)
        return _respond(revision, request)

    def put(self, request, id):
        item = self.get_item()
        denial = services.get_propose_denial(request.user, item)
        if denial:
            raise PermissionDenied(denial)

        existing = services.open_revision(item)
        serializer = input_serializer_for(item)(
            data=request.data, partial=True,
            context={'request': request, 'item': item, 'revision': existing},
        )
        serializer.is_valid(raise_exception=True)

        revision = services.save_revision(item, request.user, serializer.validated_data)
        return _respond(revision, request, status.HTTP_200_OK if existing else status.HTTP_201_CREATED)

    def delete(self, request, id):
        revision = services.get_item_revision(self.get_item(), request.user)
        services.discard(revision, request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)


class ItemRevisionActionView(APIView):
    """POST /api/v1/<blogs|videos>/<id>/revision/<submit|withdraw|approve|request-changes|reject>/"""

    permission_classes = [IsAuthenticated]
    model = None
    action = None

    def post(self, request, id):
        item = get_object_or_404(self.model.objects.visible_to(request.user), pk=id)
        revision = services.get_item_revision(item, request.user)

        if self.action == 'submit':
            revision = services.submit(revision, request.user)
        elif self.action == 'withdraw':
            revision = services.withdraw(revision, request.user)
        elif self.action == 'approve':
            revision = services.approve(revision, request.user)
        elif self.action == 'request_changes':
            revision = services.request_changes(revision, request.user, request.data.get('reason', ''))
        elif self.action == 'reject':
            revision = services.reject(revision, request.user, request.data.get('reason', ''))
        return _respond(revision, request)


class RevisionDetailView(APIView):
    """
    GET /api/v1/revisions/<id>/  Any revision by id, open or closed, for the
    Review page's deep link (?view=revision:<id>) and notifications.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request, id):
        revision = get_object_or_404(Revision.objects.select_related(*RELATED), pk=id)
        if not services.can_view(request.user, revision):
            raise NotFound()
        _refresh_file(revision)
        return _respond(revision, request)
