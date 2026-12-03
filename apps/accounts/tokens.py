"""
Signed, expiring tokens for links in account emails (Django's reset-token system).
They expire after PASSWORD_RESET_TIMEOUT (3 days by default) and stop working
once the state they protect changes (e.g. the email is confirmed).
"""

from django.contrib.auth.tokens import PasswordResetTokenGenerator
from django.core.exceptions import ValidationError
from django.utils.encoding import force_bytes,force_str
from django.utils.http import urlsafe_base64_decode,urlsafe_base64_encode

class EmailVerificationTokenGenerator(PasswordResetTokenGenerator):
    key_salt = 'apps.accounts.tokens.EmailVerificationTokenGenerator'

    def _make_hash_value(self, user, timestamp):
        # invalid once confiremd , or if the email changes
        return f'{user.pk}{timestamp}{user.email}{user.email_verified}'

email_verification_token = EmailVerificationTokenGenerator()

def encode_uid(user):
    return urlsafe_base64_encode(force_bytes(user.pk))

def user_from_uid(uidb64):
    """The user a link points to, or None for a broken or unknown link."""
    from .models import User

    try:
        pk = force_str(urlsafe_base64_decode(uidb64))
        return User.objects.get(pk=pk)
    except (TypeError,ValueError,OverflowError,ValidationError,User.DoesNotExist):
        return None