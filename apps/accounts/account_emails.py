from django.conf import settings
from django.contrib.auth.tokens import default_token_generator
from .emails import send_email
from .tokens import email_verification_token,encode_uid
from .email_change import email_change_link

# email change
def send_email_change_confirmation(user,new_email):
    send_email(
        to=new_email,
        subject='Confirm your new email for Unbox',
        template='email_change_confirm',
        context={'name':user.name,'link':email_change_link(user,new_email),'new_email':new_email}
    )

def send_email_changed_notice(old_email,name,new_email):
    send_email(
        to=old_email,
        subject='Your Unbox email was changed',
        template='email_changed_notice',
        context={'name':name,'new_email':new_email}
    )

# signup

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

# passwords

def send_password_reset_email(user):
    link = (
            f'{settings.DASHBOARD_URL}/reset-password'
            f'?uid={encode_uid(user)}&token={default_token_generator.make_token(user)}'
        )
    
    send_email(
        to=user.email,
        subject='Reset your unbox password',
        template='password_reset',
        context={'name':user.name,'link':link}
    )

def send_password_changed_email(user):
    send_email(
        to=user.email,
        subject='Your Unbox password was changed',
        template='password_changed',
        context={'name':user.name}
    )

def send_invite_email(user,inviter_name):
    link = (
        f'{settings.DASHBOARD_URL}/reset-password'
        f'?uid={encode_uid(user)}&token={default_token_generator.make_token(user)}&invite=1'
    )
    send_email(
        to=user.email,
        subject="You're invited to contribute to Unbox",
        template='invite',
        context={'name':user.name, 'inviter':inviter_name,'link':link},
)

def send_application_approved_email(user):
    send_email(
        to=user.email,
        subject="You're approved to contribute to Unbox",
        template='application_approved',
        context={'name':user.name},
    )

def send_application_declined_email(email,name,reason=''):
    # takes plain values : teh account is deleted right after
    send_email(
        to=email,
        subject='Your Unbox application',
        template='application_declined',
        context={'name':name , 'reason':reason}
    )