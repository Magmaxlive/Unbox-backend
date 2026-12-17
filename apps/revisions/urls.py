from django.urls import path

from apps.comments.views import RevisionCommentsView
from apps.moderation.history import HistoryView

from .models import Revision
from .views import ItemRevisionActionView, ItemRevisionView, RevisionDetailView


def item_revision_urls(model, prefix):
    """The revision routes under /blogs/<id>/ and /videos/<id>/ (prefix: 'blog' | 'video')."""
    return [
        path('<uuid:id>/revision/', ItemRevisionView.as_view(model=model), name=f'{prefix}-revision'),
        *[
            path(f'<uuid:id>/revision/{action.replace("_", "-")}/',
                 ItemRevisionActionView.as_view(model=model, action=action),
                 name=f'{prefix}-revision-{action.replace("_", "-")}')
            for action in ('submit', 'withdraw', 'approve', 'request_changes', 'reject')
        ],
    ]


urlpatterns = [
    path('<uuid:id>/', RevisionDetailView.as_view(), name='revision-detail'),
    path('<uuid:id>/comments/', RevisionCommentsView.as_view(), name='revision-comments'),
    path('<uuid:id>/history/', HistoryView.as_view(model=Revision), name='revision-history'),
]
