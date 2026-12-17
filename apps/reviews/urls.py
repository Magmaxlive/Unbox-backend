from django.urls import path

from .reasons import ReasonTemplateDetailView, ReasonTemplateListView, ReasonTemplateReorderView
from .views import ReviewQueueView

urlpatterns = [
    path('', ReviewQueueView.as_view(), name='review-queue'),
    path('reasons/', ReasonTemplateListView.as_view(), name='review-reasons'),
    path('reasons/reorder/', ReasonTemplateReorderView.as_view(), name='review-reasons-reorder'),
    path('reasons/<uuid:id>/', ReasonTemplateDetailView.as_view(), name='review-reason-detail'),
]
