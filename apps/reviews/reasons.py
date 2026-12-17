"""
Review reason templates: admin-only.
  GET  /api/v1/reviews/reasons/              all, in order (?active=true: only active, for the pickers)
  POST /api/v1/reviews/reasons/              add one (goes to the end)
  GET/PATCH/DELETE /api/v1/reviews/reasons/<id>/
  POST /api/v1/reviews/reasons/reorder/      {"ids": [...every id, in the new order]}
"""

from django.db import transaction
from rest_framework import generics, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.permissions import IsAdminRole

from .models import ReviewReasonTemplate
from .serializers import ReorderSerializer, ReviewReasonTemplateSerializer

PERMISSIONS = [IsAuthenticated, IsAdminRole]


class ReasonTemplateListView(generics.ListCreateAPIView):
    serializer_class = ReviewReasonTemplateSerializer
    permission_classes = PERMISSIONS
    pagination_class = None   # a short list, always shown whole

    def get_queryset(self):
        queryset = ReviewReasonTemplate.objects.all()
        if self.request.query_params.get('active') in ('true', '1'):
            queryset = queryset.filter(is_active=True)
        return queryset

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)


class ReasonTemplateDetailView(generics.RetrieveUpdateDestroyAPIView):
    serializer_class = ReviewReasonTemplateSerializer
    permission_classes = PERMISSIONS
    queryset = ReviewReasonTemplate.objects.all()
    lookup_field = 'id'
    http_method_names = ['get', 'patch', 'delete']


class ReasonTemplateReorderView(APIView):
    permission_classes = PERMISSIONS

    def post(self, request):
        serializer = ReorderSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        with transaction.atomic():
            templates = {t.pk: t for t in ReviewReasonTemplate.objects.select_for_update()}
            for position, pk in enumerate(serializer.validated_data['ids']):
                templates[pk].order = position
            ReviewReasonTemplate.objects.bulk_update(templates.values(), ['order'])

        data = ReviewReasonTemplateSerializer(ReviewReasonTemplate.objects.all(), many=True).data
        return Response(data, status=status.HTTP_200_OK)
