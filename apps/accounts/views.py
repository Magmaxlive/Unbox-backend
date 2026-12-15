from django.shortcuts import render
from rest_framework import generics,permissions,status,filters
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.views import TokenObtainPairView,TokenRefreshView
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.exceptions import InvalidToken,TokenError
from .serializers import *
from django.conf import settings
from rest_framework_simplejwt.serializers import TokenRefreshSerializer
from django.middleware.csrf import get_token
from django.views.decorators.csrf import ensure_csrf_cookie
from rest_framework.decorators import api_view,permission_classes,authentication_classes
from .permissions import enforce_csrf,IsAdminRole,IsSuperAdmin
from apps.core.pagination import StandardResultsPagination
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework.exceptions import AuthenticationFailed
from django.contrib.auth.tokens import default_token_generator
from .services import *

from django.db import IntegrityError

from django.db.models import Count,IntegerField,OuterRef,Q,Subquery,Value
from django.db.models.functions import Coalesce
from django.shortcuts import get_object_or_404
from .sessions import logout_everywhere

from django.db import transaction
from rest_framework.throttling import ScopedRateThrottle

from .account_emails import send_verification_email,send_email_change_confirmation,send_email_changed_notice
from .tokens import email_verification_token,user_from_uid
from .email_change import read_email_change_token

from rest_framework_simplejwt.settings import api_settings as jwt_settings
from rest_framework_simplejwt.state import token_backend

# Create your views here.
@ensure_csrf_cookie
@api_view(['GET'])
@permission_classes([permissions.AllowAny])
@authentication_classes([])
def csrf_token_view(request):
    return Response({
        'csrfToken':get_token(request)
    })


ACCESS_COOKIE_MAX_AGE = 15 * 60
REFRESH_COOKIE_MAX_AGE = 7 * 24 * 60 * 60


def set_auth_cookies(response, access_token, refresh_token=None):
    """The session cookies, set identically by login, refresh and change-password."""
    secure = not settings.DEBUG
    response.set_cookie(
        key=settings.AUTH_COOKIE_ACCESS,
        value=str(access_token),
        httponly=True,
        secure=secure,
        samesite='Lax',
        path='/',
        max_age=ACCESS_COOKIE_MAX_AGE,
    )
    if refresh_token is not None:
        response.set_cookie(
            key=settings.AUTH_COOKIE_REFRESH,
            value=str(refresh_token),
            httponly=True,
            secure=secure,
            samesite='Lax',
            path='/api/v1/auth/',
            max_age=REFRESH_COOKIE_MAX_AGE,
        )

def clear_auth_cookies(response):
    response.delete_cookie(settings.AUTH_COOKIE_ACCESS, path='/', samesite='Lax')
    response.delete_cookie(settings.AUTH_COOKIE_REFRESH, path='/api/v1/auth/', samesite='Lax')

class RegisterView(APIView):
    """POST /api/v1/auth/register/  Public sign-up: a pending, unverified contributor."""

    permission_classes = [permissions.AllowAny]
    authentication_classes = []
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'signup' 

    SUCCESS = {'detail' : 'Thanks! Check your email to confirm your address.'}

    def post(self,request):
        enforce_csrf(request)

        # honeypot filled in: a bot. Pretend success, create nothing.
        if request.data.get('website'):
            return Response(self.SUCCESS, status=status.HTTP_201_CREATED)

        serializer = RegisterSerializer(data=request.data,context={})
        serializer.is_valid(raise_exception=True)

        with transaction.atomic():
            user = serializer.save()
            send_verification_email(user)  #sent after commit

        return Response(self.SUCCESS , status=status.HTTP_201_CREATED)


class VerifyEmailView(APIView):
    """POST /api/v1/auth/verify-email/  {uid, token} from the emailed link."""

    permission_classes = [permissions.AllowAny] 
    authentication_classes = []

    def post(self,request):
        enforce_csrf(request)

        user = user_from_uid(request.data.get('uid',''))
        token = request.data.get('token','')

        # already confirmed (e.g the link clicked twice): fine
        if user and user.email_verified:
            return Response({'detail':'Your email is already confirmed','approval_status':user.approval_status})

        if not user or not email_verification_token.check_token(user,token):
            return Response(
                {'detail' : 'This link is invalid or has expired. You can request a new one.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        user.email_verified = True
        user.save(update_fields=['email_verified'])

         # the application is now visible to admins: let them know
        if not user.is_approved:
            from apps.notifications.services import notify_admins, Kind
            about = user.about.strip()
            notify_admins(
                kind=Kind.NEW_APPLICATION,
                title=f'New contributor application: {user.name}',
                message=(about[:200] + '…') if len(about) > 200 else about,
                link='/admin/users?status=pending',
            )

        return Response({
            'detail' : 'Thanks, your email is confirmed. Our team will review your application.',
            'approval_status' : user.approval_status,
        })


class ResendVerificationView(APIView):
    """POST /api/v1/auth/resend-verification/  {email}. Never reveals whether it exists."""

    permission_classes = [permissions.AllowAny]
    authentication_classes = []
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'account_email'

    def post(self,request):
        enforce_csrf(request)

        serializer = EmailRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        email = User.objects.normalize_email(request.data.get('email','') or '')
        user = User.objects.filter(email__iexact=email).first() if email else None


        if user and not user.email_verified and not user.is_approved:
            with transaction.atomic():
                send_verification_email(user)

        return Response({
            'detail' : "If there's an unconfirmed application for that email, we've sent a new link."
        })



class LoginView(TokenObtainPairView):
    serializer_class = LoginSerializer
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'login'

    def post(self, request, *args, **kwargs):
        enforce_csrf(request)
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        access_token = serializer.validated_data['access']
        refresh_token = serializer.validated_data['refresh']

        response = Response(
            {'message':'Login successfull'},
            status=status.HTTP_200_OK,
        )

        
        set_auth_cookies(response,access_token,refresh_token)
        return response

class CurrentUserView(generics.RetrieveUpdateAPIView):
    """GET: the signed-in user. PATCH {name}: update their own name."""
    
    permission_classes = [permissions.IsAuthenticated]
    http_method_names = ['get','patch']

    def get_serializer_class(self):
        return ProfileSerializer if self.request.method == 'PATCH' else UserSerializer

    def get_object(self):
        return self.request.user

def _session_end_reason(refresh_token):
    """
    Why a refresh failed, for the dashboard's message. The token's signature and
    expiry are verified (so a forged token reveals nothing); the blacklist isn't,
    since a deactivated user's tokens are blacklisted on purpose.
    """
    try:
        payload = token_backend.decode(refresh_token, verify=True)
    except Exception:
        return 'expired'   # malformed, tampered or genuinely expired

    user = User.objects.filter(pk=payload.get(jwt_settings.USER_ID_CLAIM)).first()
    if user and not user.is_active:
        return 'account_deactivated'
    if user and not user.is_approved:
        return 'pending_approval'
    return 'expired'

class CookieTokenRefreshView(APIView):
    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    @staticmethod
    def _end_session(code):
        response = Response(
            {'detail': 'Your session has ended.', 'code': code},
            status=status.HTTP_401_UNAUTHORIZED,
        )
        clear_auth_cookies(response)
        return response

    def post(self, request):
        enforce_csrf(request)
        refresh_token = request.COOKIES.get(settings.AUTH_COOKIE_REFRESH)

        if not refresh_token:
            return self._end_session('expired')

        serializer = TokenRefreshSerializer(data={'refresh': refresh_token})

        try:
            serializer.is_valid(raise_exception=True)

        except (InvalidToken, TokenError, AuthenticationFailed):
            # expired, blacklisted (e.g. deactivated: tokens cancelled) or refused
            return self._end_session(_session_end_reason(refresh_token))

        tokens = serializer.validated_data

        response = Response(
            {'message': 'Token refreshed successfully'},
            status=status.HTTP_200_OK,
        )
        set_auth_cookies(response, tokens['access'], tokens.get('refresh'))
        return response

class LogoutView(APIView):
    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    def post(self,request):
        enforce_csrf(request)
        refresh_token = request.COOKIES.get(settings.AUTH_COOKIE_REFRESH)

        response = Response(
            {'message':'Logged out Successfully'},
            status=status.HTTP_200_OK,
        )

        if refresh_token:
            try:
                RefreshToken(refresh_token).blacklist()
            except(InvalidToken,TokenError) :
                pass

        clear_auth_cookies(response)

        return response


def _content_count(model, field='contributor'):
    """How many `model` rows point to each user through `field` (0 if none)."""
    counts = (
        model.objects.filter(**{field: OuterRef('pk')})
        .order_by()
        .values(field)
        .annotate(total=Count('pk'))
        .values('total')
    )
    return Coalesce(Subquery(counts, output_field=IntegerField()), Value(0))

USER_STATUS_FILTER = {
    # application appear only once the email is confirmed
    'pending':Q(approval_status=User.ApprovalStatus.PENDING,email_verified=True),
    'active':Q(approval_status=User.ApprovalStatus.APPROVED,is_active=True),
    'deactivated':Q(approval_status=User.ApprovalStatus.APPROVED,is_active=False)
}


class UsersListCreateview(generics.ListCreateAPIView):
    """
    GET  /api/v1/auth/users/?status=pending|active|deactivated&role=&search=
    POST /api/v1/auth/users/  {name, email}: invite a contributor
    """
    pagination_class = StandardResultsPagination
    permission_classes = [permissions.IsAuthenticated,IsSuperAdmin]
    serializer_class = AdminUserSerializer
    filter_backends = [filters.SearchFilter,filters.OrderingFilter]
    search_fields = ['name','email']
    ordering_fields = ['date_joined','name','last_login']

    def get_queryset(self):
        from apps.blogs.models import Blog
        from apps.videos.models import Video
        from apps.media_assets.models import Media_asset

        status_filter = USER_STATUS_FILTER.get(
            self.request.query_params.get('status','active'),
            USER_STATUS_FILTER['active'],
        )

        queryset = (
            User.objects.filter(status_filter)
            .select_related('approved_by')
            .annotate(blog_count=_content_count(Blog),video_count=_content_count(Video),upload_count=_content_count(Media_asset,'uploaded_by'))
        )

        role = self.request.query_params.get('role')
        if role == 'super_admin':
            queryset = queryset.filter(role=User.Role.ADMIN,is_superuser=True)
        if role == 'admin':
            queryset = queryset.filter(role=User.Role.ADMIN,is_superuser=False)
        if role == 'contributor':
            queryset = queryset.filter(role=User.Role.CONTRIBUTOR)

        # peding : oldest application first
        if self.request.query_params.get('status') == 'pending':
            return queryset.order_by('date_joined')
        return queryset.order_by('-date_joined')


    def create(self, request, *args, **kwargs):
        serializer = InviteuserSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = invite_user(request.user,**serializer.validated_data)
        return Response(AdminUserSerializer(user).data,status=status.HTTP_201_CREATED)


class UserCountsView(APIView):
    """GET /api/v1/auth/users/counts/  Tab counts and the sidebar badge."""
    permission_classes = [permissions.IsAuthenticated,IsSuperAdmin]

    def get(self,request):
        return Response({
            name: User.objects.filter(condition).count()
            for name,condition in USER_STATUS_FILTER.items()
        })

class UserActionView(APIView):
    """POST /api/v1/auth/users/<id>/<action>/"""
    permission_classes = [permissions.IsAuthenticated,IsSuperAdmin]
    action = None

    MESSAGES = {
        'approve': 'Application approved. They have been emailed.',
        'decline': 'Application declined. They have been emailed.',
        'deactivate': 'Account deactivated. They have been logged out.',
        'reactivate': 'Account reactivated.',
        'send-password-link': 'A password link has been emailed.',
        'delete':'Account deleted',
    }

    def post(self,request,id):
        user = get_object_or_404(User,pk=id)
        admin = request.user

        if self.action == 'approve':
            approve_application(admin,user)
        elif self.action == 'decline':
            serializer = DeclineSerializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            decline_application(user,serializer.validated_data['reason'])
        elif self.action == 'deactivate':
            deactivate_user(admin,user)
        elif self.action == 'reactivate':
            reactivate_user(admin,user)
        elif self.action == 'send-password-link':
            send_password_link(admin,user)
        elif self.action == 'delete':
            delete_user(admin,user)

        return Response({'detail':self.MESSAGES[self.action]})


# password views
class PasswordResetRequestView(APIView):
    """POST /api/v1/auth/password-reset/  {email}. Never reveals whether it exists."""

    permission_classes = [permissions.AllowAny]
    authentication_classes = []
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'account_email'

    def post(self, request):
        enforce_csrf(request)

        serializer = EmailRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        email = User.objects.normalize_email(request.data.get('email', '') or '')
        user = User.objects.filter(email__iexact=email).first() if email else None

        # only accounts that can actually log in
        if user and user.is_active and user.is_approved:
            with transaction.atomic():
                send_password_reset_email(user)

        return Response({
            'detail': "If an account exists for that email, we've sent a link to reset the password.",
        })


class PasswordResetConfirmView(APIView):
    """
    POST /api/v1/auth/password-reset/confirm/  {uid, token, new_password}
    Used for both "forgot password" links and invitations.
    """

    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    def post(self, request):
        enforce_csrf(request)

        serializer = PasswordResetConfirmSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        user = user_from_uid(data['uid'])
        if (
            not user
            or not user.is_active
            or not user.is_approved
            or not default_token_generator.check_token(user, data['token'])
        ):
            return Response(
                {'detail': 'This link is invalid or has expired. Please request a new one.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer.check_new_password(data['new_password'], user)

        with transaction.atomic():
            user.set_password(data['new_password'])
            user.email_verified = True        # the emailed link proves they own the address
            user.save(update_fields=['password', 'email_verified'])
            logout_everywhere(user)
            send_password_changed_email(user)

        return Response({'detail': 'Your password has been set. You can now log in.'})


class ChangePasswordView(APIView):
    """POST /api/v1/auth/change-password/  {current_password, new_password}. Logged in."""

    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        serializer = ChangePasswordSerializer(data=request.data, context={'request': request})
        serializer.is_valid(raise_exception=True)
        user = request.user

        with transaction.atomic():
            user.set_password(serializer.validated_data['new_password'])
            user.save(update_fields=['password'])
            logout_everywhere(user)            # other devices are signed out
            send_password_changed_email(user)

        # ...but this one stays signed in, with fresh tokens
        refresh = RefreshToken.for_user(user)
        response = Response({'detail': 'Your password has been changed.'})
        set_auth_cookies(response, refresh.access_token, refresh)
        return response


class ChangeEmailRequestView(APIView):
    """POST /api/v1/auth/change-email/  {new_email, current_password}. Logged in."""
    permission_classes = [permissions.IsAuthenticated]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = 'account_email'

    def post(self,request):
        serializer = ChangeEmailSerializer(data=request.data,context={'request':request})
        serializer.is_valid(raise_exception=True)
        new_email = serializer.validated_data['new_email']

        with transaction.atomic():
            send_email_change_confirmation(request.user,new_email)

        return Response({
            'detail' : f'We sent a confirmation link to {new_email}. Your email changes once you open it.'
        })


class ChangeEmailConfirmView(APIView):
    """POST /api/v1/auth/change-email/confirm/  {token} from the emailed link."""
    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    INVALID = 'This link is ivalid, has expired, or has already been used.'

    def post(self,request):
        enforce_csrf(request)

        payload = read_email_change_token(request.data.get('token',''))
        user = User.objects.filter(pk=payload['uid']).first() if payload else None

        # the account's email must still be the one the link was made for (single use)
        if not user or user.email != payload['old']:
            return Response({'detail':self.INVALID}, status=status.HTTP_400_BAD_REQUEST)

        new_email = payload['new']
        if User.objects.filter(email__iexact=new_email).exclude(pk=user.pk).exists():
            return Response(
                {'detail':'That email is now used by another account.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        old_email = user.email
        try:
            with transaction.atomic():
                user.email = new_email
                user.email_verified = True  # the link proves they own it
                user.save(update_fields=['email','email_verified'])
                send_email_changed_notice(old_email,user.name,new_email)
        except IntegrityError:
            # registered by someone else at the same moment
            return Response(
                {'detail':'That email is now used by another account.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response({'detail':'Your email has been changed.','email':new_email})