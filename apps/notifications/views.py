from django.shortcuts import render
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import generics,permissions
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.pagination import StandardResultsPagination

from .models import Notification
from .serializer import NotificationSerializer

class NotificationListView(generics.ListAPIView):
    """GET /api/v1/notifications/?unread=1  The signed-in user's notifications, newest first."""

    serializer_class = NotificationSerializer
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = StandardResultsPagination

    def get_queryset(self):
        queryset = Notification.objects.filter(recipient=self.request.user)
        if self.request.query_params.get('unread') in ('1','true'):
            queryset = queryset.filter(read_at__isnull=True)
        return queryset


class UnreadCountView(APIView):
    """GET /api/v1/notifications/unread-count/  For the bell badge (cheap, polled)."""

    permission_classes = [permissions.IsAuthenticated]

    def get(self,request):
        count = Notification.objects.filter(recipient=request.user, read_at__isnull=True).count()
        return Response({'count':count})
