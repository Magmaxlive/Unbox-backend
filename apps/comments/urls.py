from django.urls import path

from .views import CommentDetailView, ItemCommentsView

urlpatterns = [
    path('<uuid:id>/', CommentDetailView.as_view(), name='comment-detail'),
]


def item_comment_urls(model, prefix):
    """/blogs/<id>/comments/ and /videos/<id>/comments/ (prefix: 'blog' | 'video')."""
    return [path('<uuid:id>/comments/', ItemCommentsView.as_view(model=model), name=f'{prefix}-comments')]
