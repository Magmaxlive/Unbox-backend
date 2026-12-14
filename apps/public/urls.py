from django.urls import path

from .views import *

urlpatterns = [
    path('home/',HomeView.as_view(),name='public-home'),
    path('videos/',VideoListView.as_view(),name='public-video-list'),
    path('videos/<slug:slug>/',VideoDetailView.as_view(),name='public-video-detail'),
    path('blogs/',BlogListView.as_view(),name='public-blog-list'),
    path('blogs/<slug:slug>/',BlogDetailsView.as_view(),name='public-blog-detail'),
    path('categories/',CategoryListView.as_view(),name='public-category-list'),
    path('categories/<slug:slug>/',CategoryDetailView.as_view(),name='public-category-detail'),
    path('sitemap/', SitemapView.as_view(), name='public-sitemap'),
]