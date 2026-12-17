from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.exceptions import NotFound
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.revisions.models import Revision

from . import services
from .models import ReviewComment
from .serializers import CommentEditSerializer, CommentInputSerializer, CommentSerializer


class CommentListMixin:
    """GET: the comments this user may read (newest last). POST {body, internal?}: add one."""

    permission_classes = [IsAuthenticated]

    def get_target(self):
        raise NotImplementedError

    def get(self, request, id):
        target = self.get_target()
        comments = services.comments_for(request.user, target)
        return Response(CommentSerializer(comments, many=True, context={'request': request}).data)

    def post(self, request, id):
        target = self.get_target()
        serializer = CommentInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        comment = services.add_comment(request.user, target, **serializer.validated_data)
        return Response(CommentSerializer(comment, context={'request': request}).data, status=status.HTTP_201_CREATED)


class ItemCommentsView(CommentListMixin, APIView):
    """/api/v1/<blogs|videos>/<id>/comments/"""

    model = None

    def get_target(self):
        return get_object_or_404(self.model.objects.visible_to(self.request.user), pk=self.kwargs['id'])


class RevisionCommentsView(CommentListMixin, APIView):
    """/api/v1/revisions/<id>/comments/"""

    def get_target(self):
        revision = get_object_or_404(Revision, pk=self.kwargs['id'])
        if not services.can_see_target(self.request.user, revision):
            raise NotFound()
        return revision


class CommentDetailView(APIView):
    """/api/v1/comments/<id>/  PATCH {body} (writer, 15 minutes) | DELETE (writer, 15 minutes; admins any time)"""

    permission_classes = [IsAuthenticated]

    def get_comment(self):
        comment = get_object_or_404(
            ReviewComment.objects.select_related('author', 'blog', 'video', 'revision'), pk=self.kwargs['id'],
        )
        if not services.can_see_comment(self.request.user, comment):
            raise NotFound()
        return comment

    def patch(self, request, id):
        comment = self.get_comment()
        serializer = CommentEditSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        comment = services.edit_comment(request.user, comment, serializer.validated_data['body'])
        return Response(CommentSerializer(comment, context={'request': request}).data)

    def delete(self, request, id):
        services.delete_comment(request.user, self.get_comment())
        return Response(status=status.HTTP_204_NO_CONTENT)
