import json
import logging
import threading
import time
import urllib.request

from django.conf import settings
from django.db import transaction

logger = logging.getLogger(__name__)

def _send(url,secret,tags,delay):
    if delay:
        time.sleep(delay)
    request = urllib.request.Request(
        url,
        data=json.dumps({'tags':tags}).encode(),
        headers={'Content-Type':'application/json','X-Revalidate-Secret':secret},
        method='POST',
    )
    try:
        with urllib.request.urlopen(request,timeout=5) as response:
            response.read()
    except Exception:
        logger.warning('Could not refresh the public site (tags: %s)', tags, exc_info=True)


def revalidate_public_site(tags):
    """Tell the public site that this kind of content changed. Safe to call anywhere."""
    url = settings.PUBLIC_SITE_REVALIDATE_URL
    secret = settings.PUBLIC_SITE_REVALIDATE_SECRET
    if not url or not secret:
        return

    tags = sorted(set(tags))
    delay = settings.PUBLIC_SITE_REVALIDATE_DELAY

    def start():
        threading.Thread(target=_send,args=(url,secret,tags,delay),daemon=True).start()

    transaction.on_commit(start)