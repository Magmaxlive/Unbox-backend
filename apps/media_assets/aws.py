"""Shared AWS credential handling for boto3 clients."""

from django.conf import settings


def aws_credentials():
    """
    Explicit keys are for local development only.

    On the server both settings are empty, and boto3 then finds the EC2
    instance role by itself. Passing empty strings would stop it doing that,
    so in that case we pass nothing at all.
    """
    if settings.AWS_ACCESS_KEY_ID and settings.AWS_SECRET_ACCESS_KEY:
        return {
            'aws_access_key_id': settings.AWS_ACCESS_KEY_ID,
            'aws_secret_access_key': settings.AWS_SECRET_ACCESS_KEY,
        }
    return {}