from django.conf import settings

from .emails import send_email
from .tokens import email_verification_token,encode_uid

def send_verification_email(user):
    link = (
        f'{settings.DASHBOARD_URL}/verify-email'
        f'?uid={encode_uid(user)}&token={email_verification_token.make_token(user)}'
    )

    send_email(
        to=user.email,
        subject='Confirm you email for Unbox',
        template='verify_email',
        context={'name':user.name, 'link':link},
    )


