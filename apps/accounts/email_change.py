"""
Email changes: the pending change travels inside a signed, expiring link,
sent to the NEW address. Nothing is stored until it's clicked.
"""

from django.conf import settings
from django.core import signing

SALT = 'apps.accounts.email_change'
MAX_AGE_SECONDS = 3*24*60*60   #3 days

def make_email_change_token(user,new_email):
    # includes the current email: once the change happens, the link stops working
    return signing.dumps(
        {'uid':str(user.pk), 'old':user.email,'new':new_email},
        salt=SALT,
    )

def read_email_change_token(token):
    """The payload, or None if the link was altered or has expired."""
    try:
        return signing.loads(token,salt=SALT,max_age=MAX_AGE_SECONDS)
    except signing.BadSignature:
        return None

def email_change_link(user,new_email):
    return f'{settings.DASHBOARD_URL}/confirm-email-change?token={make_email_change_token(user,new_email)}'