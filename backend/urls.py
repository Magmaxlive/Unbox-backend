
from django.contrib import admin
from django.urls import path,include
from drf_spectacular.views import (SpectacularAPIView,SpectacularSwaggerView)
from django.conf import settings
from apps.core.admin_cleanup import hide_admin_models

admin.site.site_url = settings.PUBLIC_SITE_URL

hide_admin_models()

urlpatterns = [
    # auth
    path('admin/', admin.site.urls),
    path('api/v1/auth/',include('apps.accounts.urls')),

    # category
    path('api/v1/category/',include('apps.categories.urls')),

    # blogs
    path('api/v1/blogs/',include('apps.blogs.urls')),

    # media
    path('api/v1/media/',include('apps.media_assets.urls')),

    # video
    path('api/v1/videos/',include('apps.videos.urls')),

    # reviews
    path('api/v1/reviews/',include('apps.reviews.urls')),
    path('api/v1/revisions/',include('apps.revisions.urls')),
    path('api/v1/comments/',include('apps.comments.urls')),

    # notifications
    path('api/v1/notifications/',include('apps.notifications.urls')),

    # dashboard
    path('api/v1/dashboard/',include('apps.reviews.dashboard_urls')),

    # public
    path('api/v1/public/',include('apps.public.urls')),

]

# API docs (drf-spectacular): only when API_DOCS_ENABLED (default: local dev only)
if settings.API_DOCS_ENABLED:
    urlpatterns += [
        path('api/schema/',SpectacularAPIView.as_view(),name='schema'),
        path('api/docs/',SpectacularSwaggerView.as_view(url_name='schema'),name='swagger-ui'),
    ]