from django.urls import path
from .views import *
from .models import Blog
from apps.comments.urls import item_comment_urls
from apps.moderation.history import HistoryView
from apps.revisions.urls import item_revision_urls

urlpatterns = [
    path('',Blog_list_create_View.as_view(),name='blogs'),
    path('<uuid:id>/',BlogDetailView.as_view(),name='blogs'),

    # editorial workflow
    path('<uuid:id>/submit/',BlogTransitionView.as_view(transition='submit'),name='blog-submit'),
    path('<uuid:id>/withdraw/',BlogTransitionView.as_view(transition='withdraw'),name='blog-withdraw'),
    path('<uuid:id>/publish/',BlogTransitionView.as_view(transition='publish'),name='blog-publish'),
    path('<uuid:id>/reject/',BlogTransitionView.as_view(transition='reject'),name='blog-reject'),
    path('<uuid:id>/request-changes/',BlogTransitionView.as_view(transition='request_changes'),name='blog-request-changes'),
    path('<uuid:id>/archive/',BlogTransitionView.as_view(transition='archive'),name='blog-archive'),
    path('<uuid:id>/restore/',BlogTransitionView.as_view(transition='restore'),name='blog-restore'),

    # history
    path('<uuid:id>/activity/',BlogActivityView.as_view(),name='blog-activity'),

    # bulk actions
    path('bulk/delete/',BlogBulkDeleteView.as_view(),name='blog-bulk-delete'),
    path('bulk/archive/',BlogBulkTransitionView.as_view(transition='archive'),name='blog-bulk-archive'),
    path('bulk/restore/', BlogBulkTransitionView.as_view(transition='restore'), name='blog-bulk-restore'),
    path('bulk/category/', BlogBulkCategoryView.as_view(), name='blog-bulk-category'),


    # proposed changes to a published or archived blog
    *item_revision_urls(Blog, 'blog'),
    *item_comment_urls(Blog, 'blog'),
    path('<uuid:id>/history/', HistoryView.as_view(model=Blog), name='blog-history'),
]