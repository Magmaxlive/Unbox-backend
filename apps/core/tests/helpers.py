"""
Shared test helpers: safe settings, base test cases, and small factories.

Every test case should inherit from UnboxTestCase or UnboxAPITestCase. They:
  - override settings that .env would otherwise point at real services
    (AWS, CloudFront, the public site, oEmbed checks),
  - use a fresh local-memory cache (throttle counters) for every test,
  - give every throttle scope a generous rate (use `throttle_rates()` to tighten one),
  - fail loudly if anything tries to reach the network.
"""

import html
import itertools
import re
import uuid
from contextlib import contextmanager
from decimal import Decimal
from unittest import mock

from django.conf import settings
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient, APITestCase
from rest_framework.throttling import SimpleRateThrottle
from rest_framework_simplejwt.tokens import RefreshToken

from apps.accounts.models import User
from apps.blogs.models import Blog
from apps.categories.models import Category
from apps.media_assets.models import Media_asset
from apps.videos.models import Video

STATUSES = ('draft', 'pending', 'published', 'changes_requested', 'rejected', 'archived')
PASSWORD = 'Correct-Horse-Battery-9'
CDN = 'https://cdn.unbox.test'

TEST_SETTINGS = dict(
    CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache', 'LOCATION': 'unbox-tests'}},
    PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'],  # fast
    MEDIA_CDN_URL=CDN,
    AWS_S3_BUCKET='unbox-test-bucket',
    AWS_S3_REGION='',  # an unmocked S3 call fails with ImproperlyConfigured
    AWS_ACCESS_KEY_ID='',
    AWS_SECRET_ACCESS_KEY='',
    CLOUDFRONT_DISTRIBUTION_ID='',
    MEDIACONVERT_ROLE_ARN='',
    PUBLIC_SITE_API_KEY='',
    PUBLIC_SITE_REVALIDATE_URL='',
    PUBLIC_SITE_REVALIDATE_SECRET='',
    PUBLIC_SITE_REVALIDATE_DELAY=0,
    VIDEO_EMBED_CHECK=False,
    DASHBOARD_URL='http://dashboard.unbox.test',
)

DEFAULT_RATES = {'signup': '1000/hour', 'account_email': '1000/hour', 'public': '1000/minute','login':'1000/minute'}


@contextmanager
def throttle_rates(**rates):
    """
    DRF reads DEFAULT_THROTTLE_RATES once at import, so override_settings can't
    change them: patch the class attribute instead.
    """
    with mock.patch.object(SimpleRateThrottle, 'THROTTLE_RATES', {**DEFAULT_RATES, **rates}):
        yield


class _GuardMixin:
    def setUp(self):
        super().setUp()
        cache.clear()

        rates = mock.patch.object(SimpleRateThrottle, 'THROTTLE_RATES', dict(DEFAULT_RATES))
        rates.start()
        self.addCleanup(rates.stop)

        def no_network(*args, **kwargs):
            raise AssertionError('Tests must not touch the network (mock it).')

        for target in ('boto3.client', 'requests.get', 'requests.post', 'urllib.request.urlopen'):
            patcher = mock.patch(target, side_effect=no_network)
            patcher.start()
            self.addCleanup(patcher.stop)


@override_settings(**TEST_SETTINGS)
class UnboxTestCase(_GuardMixin, TestCase):
    pass


@override_settings(**TEST_SETTINGS)
class UnboxAPITestCase(_GuardMixin, APITestCase):
    def login(self, user, client=None):
        """Sign in the way the dashboard does: a JWT in the access cookie."""
        return login(client or self.client, user)


def login(client, user):
    refresh = RefreshToken.for_user(user)
    client.cookies[settings.AUTH_COOKIE_ACCESS] = str(refresh.access_token)
    return refresh


def csrf_client():
    """A client that enforces CSRF like a browser (the default test client skips it)."""
    return APIClient(enforce_csrf_checks=True)


def links_in_last_email(outbox):
    """The body of the newest email, with HTML entities (&amp;) decoded."""
    return html.unescape(outbox[-1].body)


# ── factories ──

_seq = itertools.count(1)
_UNSET = object()  # lets callers pass category=None explicitly


def make_user(role='contributor', **extra):
    n = next(_seq)
    fields = dict(
        email=f'person{n}@example.test',
        name=f'Person {n}',
        role=role,
        email_verified=True,
    )
    fields.update(extra)
    password = fields.pop('password', PASSWORD)
    return User.objects.create_user(password=password, **fields)


def make_admin(**extra):
    return make_user(role='admin', **extra)


def make_super_admin(**extra):
    n = next(_seq)
    fields = dict(email=f'super{n}@example.test', name=f'Super {n}')
    fields.update(extra)
    return User.objects.create_superuser(password=PASSWORD, **fields)


def make_category(name=None, created_by=None, **extra):
    n = next(_seq)
    # a contributor, so building fixtures never adds admins (who receive notifications)
    created_by = created_by or make_user()
    return Category.objects.create(name=name or f'Category {n}', created_by=created_by, **extra)


def make_image(uploaded_by, status=Media_asset.Status.READY, **extra):
    asset_id = uuid.uuid4()
    variants = {
        'thumb': {'key': f'public/2026/01/{asset_id}-thumb.webp', 'width': 400, 'height': 225},
        'large': {'key': f'public/2026/01/{asset_id}-large.webp', 'width': 1600, 'height': 900},
    } if status == Media_asset.Status.READY else {}
    fields = dict(
        id=asset_id,
        uploaded_by=uploaded_by,
        bucket_name='unbox-test-bucket',
        storage_key=f'originals/2026/01/{asset_id}.jpg',
        file_name='photo.jpg',
        file_size=1024,
        mime_type='image/jpeg',
        media_type=Media_asset.MediaType.IMAGE,
        status=status,
        width=1600,
        height=900,
        variants=variants,
    )
    fields.update(extra)
    return Media_asset.objects.create(**fields)


def make_video_asset(uploaded_by, status=Media_asset.Status.READY, duration=Decimal('30.00'),
                     published_files=False, **extra):
    asset_id = uuid.uuid4()
    prefix = f'videos/2026/01/{asset_id}/'
    variants = {}
    if status == Media_asset.Status.READY:
        variants = {'mp4': f'{prefix}video-720p.mp4', 'poster': f'{prefix}video-poster.0000001.jpg'}
        if published_files:
            variants['public_mp4'] = f'public/{variants["mp4"]}'
            variants['public_poster'] = f'public/{variants["poster"]}'
    fields = dict(
        id=asset_id,
        uploaded_by=uploaded_by,
        bucket_name='unbox-test-bucket',
        storage_key=f'originals/2026/01/{asset_id}.mp4',
        file_name='clip.mp4',
        file_size=5_000_000,
        mime_type='video/mp4',
        media_type=Media_asset.MediaType.VIDEO,
        status=status,
        width=720,
        height=1280,
        duration=duration,
        variants=variants,
    )
    fields.update(extra)
    return Media_asset.objects.create(**fields)


def _status_dates(status):
    now = timezone.now()
    dates = {}
    if status != 'draft':
        dates['submitted_at'] = now
    if status in ('published', 'archived'):
        dates['published_at'] = now
    return dates


def make_blog(contributor=None, status='draft', category=_UNSET, complete=True, **extra):
    contributor = contributor or make_user()
    n = next(_seq)
    fields = dict(
        contributor=contributor,
        title=f'Blog {n}',
        content='<p>Some words about New Zealand.</p>',
        excerpt='A short excerpt.',
        status=status,
        **_status_dates(status),
    )
    if category is not _UNSET:
        fields['category'] = category
    elif complete:
        fields['category'] = make_category()
    if complete:
        fields['cover_image'] = make_image(contributor)
    fields.update(extra)
    return Blog.objects.create(**fields)


def make_video(contributor=None, status='draft', category=_UNSET, source_type='embed', complete=True, **extra):
    """A video; `complete=True` passes every submission check."""
    contributor = contributor or make_user()
    n = next(_seq)
    fields = dict(
        contributor=contributor,
        title=f'Video {n}',
        source_type=source_type,
        status=status,
        **_status_dates(status),
    )
    if category is not _UNSET:
        fields['category'] = category
    elif complete:
        fields['category'] = make_category()
    if complete:
        fields['thumbnail'] = make_image(contributor)
        fields['description'] = 'A short film about the coast.'
        if source_type == 'embed':
            fields.update(
                source_url='https://www.youtube.com/watch?v=dQw4w9WgXcQ',
                provider='youtube',
                external_id='dQw4w9WgXcQ',
            )
        else:
            asset = make_video_asset(contributor, published_files=status == 'published')
            fields.update(media_asset=asset, duration=asset.duration)
    fields.update(extra)
    return Video.objects.create(**fields)


# ── response checks ──

EMAIL_RE = re.compile(r'[\w.+-]+@[\w-]+(\.[\w-]+)+')

INTERNAL_KEYS = {
    'email', 'status', 'contributor', 'reviewed_by', 'reviewed_at', 'rejection_reason',
    'submitted_at', 'created_by', 'uploaded_by', 'file_name', 'storage_key', 'bucket_name',
    'variants', 'failure_reason', 'is_active', 'pending_media_asset',
}


def all_keys(data):
    if isinstance(data, dict):
        for key, value in data.items():
            yield key
            yield from all_keys(value)
    elif isinstance(data, list):
        for item in data:
            yield from all_keys(item)
