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
from .permissions import enforce_csrf,IsAdminRole
from apps.core.pagination import StandardResultsPagination
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework.exceptions import AuthenticationFailed

from django.db import transaction
from rest_framework.throttling import ScopedRateThrottle

from .account_emails import send_verification_email
from .tokens import email_verification_token,user_from_uid

# Create your views here.
@ensure_csrf_cookie
@api_view(['GET'])
@permission_classes([permissions.AllowAny])
@authentication_classes([])
def csrf_token_view(request):
    return Response({
        'csrfToken':get_token(request)
    })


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

        email = User.objects.normalize_email(request.data.get('email','') or '')
        user = User.objects.filter(email__iexact=email).first() if email else None

        if not email:
            return Response({'email' : ['Enter your email address.']},status=status.HTTP_400_BAD_REQUEST)

        if user and not user.email_verified and not user.is_approved:
            with transaction.atomic():
                send_verification_email(user)

        return Response({
            'detail' : "If there's an unconfirmed application for that email, we've sent a new link."
        })



class LoginView(TokenObtainPairView):
    serializer_class = LoginSerializer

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

        secure = not settings.DEBUG

        response.set_cookie(
            key='access_token',
            value=access_token,
            httponly=True,
            secure=secure,
            samesite='Lax',
            path='/',
            max_age=15*60
        )

        response.set_cookie(
            key='refresh_token',
            value=refresh_token,
            httponly=True,
            secure=secure,
            samesite='Lax',
            path='/api/v1/auth/',
            max_age=7 * 24 * 60 * 60,
        )
        return response

class CurrentUserView(generics.RetrieveAPIView):
    serializer_class = UserSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_object(self):
        return self.request.user

class CookieTokenRefreshView(APIView):
    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    @staticmethod
    def _end_session(code):
        response = Response(
            {'detail': 'Your session has ended.', 'code': code},
            status=status.HTTP_401_UNAUTHORIZED,
        )
        response.delete_cookie('access_token', path='/', samesite='Lax')
        response.delete_cookie('refresh_token', path='/api/v1/auth/', samesite='Lax')
        return response

    def post(self,request):
        enforce_csrf(request)
        refresh_token = request.COOKIES.get('refresh_token')

        if not refresh_token:
            return Response(
                {'detail' : 'Refresh Token missing'},
                status=status.HTTP_401_UNAUTHORIZED
            )

        serializer = TokenRefreshSerializer(
            data = {'refresh':refresh_token}
        )

        try:
            serializer.is_valid(raise_exception=True)

        except AuthenticationFailed:
            return self._end_session('account_deactivated')

        except (InvalidToken,TokenError):
           return self._end_session('expired')

        tokens = serializer.validated_data

        response = Response(
            {'message':'Token refreshed successfully'},
            status=status.HTTP_200_OK
        )

        response.set_cookie(
            key="access_token",
            value=tokens["access"],
            httponly=True,
            secure=not settings.DEBUG,
            samesite="Lax",
            path="/",
            max_age=15 * 60,
        )

        if "refresh" in tokens:
            response.set_cookie(
                key="refresh_token",
                value=tokens["refresh"],
                httponly=True,
                secure=not settings.DEBUG,
                samesite="Lax",
                path="/api/v1/auth/",
                max_age=7 * 24 * 60 * 60,
            )

        return response

class LogoutView(APIView):
    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    def post(self,request):
        enforce_csrf(request)
        refresh_token = request.COOKIES.get('refresh_token')

        response = Response(
            {'message':'Logged out Successfully'},
            status=status.HTTP_200_OK,
        )

        if refresh_token:
            try:
                RefreshToken(refresh_token).blacklist()
            except(InvalidToken,TokenError) :
                pass

        response.delete_cookie(
            'access_token',
            path='/',
            samesite='Lax'
        )

        response.delete_cookie(
            'refresh_token',
            path='/api/v1/auth/',
            samesite='Lax'
        )

        return response


class UsersListCreateview(generics.ListAPIView):
    pagination_class = StandardResultsPagination
    permission_classes = [permissions.IsAuthenticated,IsAdminRole]
    queryset = User.objects.all().order_by('-id')
    serializer_class = UserSerializer
    filter_backends = [DjangoFilterBackend,filters.SearchFilter,filters.OrderingFilter]
    filterset_fields = ['role']
    search_fields = ['name','email']