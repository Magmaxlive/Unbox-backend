from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import InvalidToken,TokenError
from rest_framework.authentication import CSRFCheck
from rest_framework.exceptions import PermissionDenied
from rest_framework import exceptions
from django.conf import settings


def _error_code(error):
    """
    The code of an AuthenticationFailed, whichever shape it has.
    simplejwt puts it in the detail dict ({'detail': ..., 'code': 'user_inactive'}),
    where get_codes() only returns the generic 'authentication_failed';
    plain DRF errors have a string detail and get_codes() returns the code.
    """
    detail = error.detail
    if isinstance(detail, dict) and 'code' in detail:
        return str(detail['code'])
    codes = error.get_codes()
    return codes if isinstance(codes, str) else None


class CookieJWTAuthentication(JWTAuthentication):
    def enforce_csrf(self,request):
        check = CSRFCheck(lambda request:None)
        check.process_request(request)
        reason = check.process_view(request,None,(),{})

        if reason:
            raise PermissionDenied(f"CSRF Failed :{reason}")

    def authenticate(self, request):
        token = request.COOKIES.get(settings.AUTH_COOKIE_ACCESS)

        if not token:
            return None

        try:
            validated_token = self.get_validated_token(token)
            user = self.get_user(validated_token)
        except(InvalidToken,TokenError):
            return None

        self.enforce_csrf(request)
        return (user,validated_token)

    def get_user(self, validated_token):
        try:
            user = super().get_user(validated_token)
        except exceptions.AuthenticationFailed as error:
            if _error_code(error) == 'user_inactive':
                raise exceptions.AuthenticationFailed({
                    'detail' : 'This account has been deactivated.',
                    'code' : 'account_deactivated',
                })
            raise

        if not user.is_approved:
            raise exceptions.AuthenticationFailed({
                'detail':'Your application is waiting for approval.',
                'code' : 'pending_approval'
            })
        return user

    def authenticate_header(self, request):
        # Without this, DRF turns 401 (not authenticated) into 403 (forbidden),
        # and the dashboard can't tell "session ended" from "not allowed".
        return 'Bearer realm="api"'