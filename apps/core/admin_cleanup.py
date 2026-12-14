from django.contrib import admin
from django.contrib.admin.exceptions import NotRegistered
from django.contrib.auth.models import Group
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken
from apps.notifications.models import Notification
from apps.moderation.models import ContentActivity

# models the team never needs to see in Django admin
HIDDEN_MODELS = [
    OutstandingToken,
    BlacklistedToken,
    Group,       # roles come from `role` and Superuser, not groups
    Notification,  
    ContentActivity  
]  


def hide_admin_models():
    for model in HIDDEN_MODELS:
        try:
            admin.site.unregister(model)
        except NotRegistered:
            pass