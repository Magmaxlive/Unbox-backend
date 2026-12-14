import hmac

from django.conf import settings
from rest_framework.throttling import AnonRateThrottle

class PublicRateThrottle(AnonRateThrottle):
    """Limit anonymous traffic, but never the public site's own server."""

    scope = 'public'

    def allow_request(self, request, view):
        key = settings.PUBLIC_SITE_API_KEY
        sent = request.headers.get('X-Unbox-Site-Key','')
        if key and hmac.compare_digest(sent.encode(), key.encode()):
            return True
        return super().allow_request(request, view)