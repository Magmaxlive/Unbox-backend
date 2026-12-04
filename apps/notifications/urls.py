from django.urls import path
from .views import *

urlpatterns = [
    path('',NotificationListView.as_view(),name='notification-list'),
    path('unread-count/',UnreadCountView.as_view(),name='notification-unread-count'),
    path('read-all/',MarkAllReadView.as_view(),name='notification-read-all'),
    path('<uuid:id>/read/',MarkReadView.as_view(),name='notification-read')
]