from django.urls import path
from .views import *
from rest_framework_simplejwt.views import TokenRefreshView

urlpatterns = [
    path('login/',LoginView.as_view(),name='login'),
    path('me/',CurrentUserView.as_view(),name='current_user'),
    path('token/refresh/',CookieTokenRefreshView.as_view(),name='token_refresh'),
    path('logout/',LogoutView.as_view(),name='logout'),
    path('csrf/',csrf_token_view,name='csrf'),
    path('users/',UsersListCreateview.as_view(),name='users'),

    path('register/',RegisterView.as_view(),name='register'),

    # email
    path('verify-email/',VerifyEmailView.as_view(),name='verify-email'),
    path('resend-verification/',ResendVerificationView.as_view(),name='resend-verification'),
]
