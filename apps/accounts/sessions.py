from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken


def logout_everywhere(user):
    """
    Cancel every refresh token this user has, so no session can be renewed.
    Access tokens die within their 15-minute lifetime (and deactivated users
    are refused at once on every request anyway).
    """
    for token in OutstandingToken.objects.filter(user=user):
        BlacklistedToken.objects.get_or_create(token=token)