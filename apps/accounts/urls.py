from django.urls import path
from .views import *
from rest_framework_simplejwt.views import TokenRefreshView

urlpatterns = [
    path('login/',LoginView.as_view(),name='login'),
    path('me/',CurrentUserView.as_view(),name='current_user'),
    path('token/refresh/',CookieTokenRefreshView.as_view(),name='token_refresh'),
    path('logout/',LogoutView.as_view(),name='logout'),
    path('csrf/',csrf_token_view,name='csrf'),
   
    path('register/',RegisterView.as_view(),name='register'),

    # email
    path('verify-email/',VerifyEmailView.as_view(),name='verify-email'),
    path('resend-verification/',ResendVerificationView.as_view(),name='resend-verification'),

    #users
    path('users/',UsersListCreateview.as_view(),name='users'), 
    path('users/counts/',UserCountsView.as_view(),name='user_counts'),
    path('users/<uuid:id>/approve/',UserActionView.as_view(action='approve'),name='user_approve'),
    path('users/<uuid:id>/decline/',UserActionView.as_view(action='decline'),name='user_decline'),
    path('users/<uuid:id>/deactivate/',UserActionView.as_view(action='deactivate'),name='user_deactivate'),
    path('users/<uuid:id>/reactivate/',UserActionView.as_view(action='reactivate'),name='user_reactivate'),
    path('users/<uuid:id>/send-password-link/',UserActionView.as_view(action='send-password-link'),name='user_password_link'),
    path('users/<uuid:id>/delete/',UserActionView.as_view(action='delete'),name='user-delete'),

    # password
    path('password-reset/', PasswordResetRequestView.as_view(), name='password_reset'),
    path('password-reset/confirm/', PasswordResetConfirmView.as_view(), name='password_reset_confirm'),
    path('change-password/', ChangePasswordView.as_view(), name='change_password'),

    # email change
    path('change-email/',ChangeEmailRequestView.as_view(),name='change_email'),
    path('change-email/confirm/',ChangeEmailConfirmView.as_view(),name='change_email_confirm'),
]
