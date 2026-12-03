import logging
from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.db import transaction
from django.template.loader import render_to_string

logger = logging.getLogger(__name__)

def _send_now(to,subject,template,context):
    context = {
        'dashboard_url' : settings.DASHBOARD_URL,
        'subject' : subject,
        **context,
    }
    text_body = render_to_string(f'emails/{template}.txt',context)
    html_body = render_to_string(f'emails/{template}.html',context)

    message = EmailMultiAlternatives(
        subject=subject,
        body=text_body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[to],
    )
    message.attach_alternative(html_body,'text/html')

    try:
        message.send()
    except Exception:
        logger.exception('Could not send "%s" emailt to %s',template,to)


def send_email(to,subject,template,context=None):
    """Queue an email for after the current transaction commits."""
    context = context or {}
    transaction.on_commit(lambda: _send_now(to,subject,template,context))