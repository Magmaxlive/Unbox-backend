from django.urls import path
from .dashboard import DashboardSummaryView

urlpatters = [
    path('summary/',DashboardSummaryView.as_view(),name='dashboard-summary')
]