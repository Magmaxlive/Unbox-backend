from django.urls import path

from .views import *
from .models import Video
from .featured import FeaturedListView, FeaturedReorderView, FeatureVideoView
from apps.comments.urls import item_comment_urls
from apps.moderation.history import HistoryView
from apps.revisions.urls import item_revision_urls

urlpatterns = [
    path('',VideoListCreateView.as_view(),name='video-list'),
    path('<uuid:id>/',VideoDetailView.as_view(),name='video-detail'),

    # editorial workflow
    path('<uuid:id>/submit/', VideoTransitionView.as_view(transition='submit'), name='video-submit'),
    path('<uuid:id>/withdraw/', VideoTransitionView.as_view(transition='withdraw'), name='video-withdraw'),
    path('<uuid:id>/publish/', VideoTransitionView.as_view(transition='publish'), name='video-publish'),
    path('<uuid:id>/reject/', VideoTransitionView.as_view(transition='reject'), name='video-reject'),
    path('<uuid:id>/request-changes/',VideoTransitionView.as_view(transition='request_changes'),name='video-request-changes'),
    path('<uuid:id>/archive/', VideoTransitionView.as_view(transition='archive'), name='video-archive'),
    path('<uuid:id>/restore/', VideoTransitionView.as_view(transition='restore'), name='video-restore'),

    # featured on the home page (admins)
    path('featured/', FeaturedListView.as_view(), name='video-featured'),
    path('featured/reorder/', FeaturedReorderView.as_view(), name='video-featured-reorder'),
    path('<uuid:id>/feature/', FeatureVideoView.as_view(), name='video-feature'),

    # a replacement file that failed processing
    path('<uuid:id>/pending-media/discard/', VideoDiscardPendingMediaView.as_view(), name='video-discard-pending-media'),

    # history
    path('<uuid:id>/activity/', VideoActivityView.as_view(), name='video-activity'),

    # bulk actions
    path('bulk/archive/',VideoBulkTransitionView.as_view(transition='archive'),name='video-bulk-archive'),
    path('bulk/restore/',VideoBulkTransitionView.as_view(transition='restore'),name='video-bulk-restore'),
    path('bulk/delete/',VideoBulkDeleteView.as_view(),name='video-bulk-delete'),
    path('bulk/category/',VideoBulkCategoryView.as_view(),name='video-bulk-category'),

    # proposed changes to a published or archived video
    *item_revision_urls(Video, 'video'),
    *item_comment_urls(Video, 'video'),
    path('<uuid:id>/history/', HistoryView.as_view(model=Video), name='video-history'),
]