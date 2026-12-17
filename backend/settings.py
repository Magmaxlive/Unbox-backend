from pathlib import Path
import os
import sys
from datetime import timedelta

import environ
from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent

env = environ.Env()
environ.Env.read_env(BASE_DIR / ".env")

# ---------------------------------------------------------------------------
# Mode
# DEBUG is False unless you set DEBUG=True (local .env only).
# ---------------------------------------------------------------------------
DEBUG = env.bool('DEBUG', default=False)
TESTING = len(sys.argv) > 1 and sys.argv[1] == 'test'
DEV = DEBUG or TESTING   # relaxed rules: local work and automated tests


def required_in_prod(name, dev_default=''):
    """
    Read an environment variable.
    In dev/tests a missing value falls back to dev_default.
    In production a missing or empty value stops the app at startup.
    """
    value = env(name, default='')
    if value:
        return value
    if DEV:
        return dev_default
    raise ImproperlyConfigured(f'{name} must be set in production.')


# Only for local use. Never use this value on a server.
_DEV_SECRET_KEY = 'django-insecure-dev-only-key-do-not-use-in-production'
SECRET_KEY = required_in_prod('SECRET_KEY', dev_default=_DEV_SECRET_KEY)

ALLOWED_HOSTS = env.list('ALLOWED_HOSTS', default=[])
if not DEV and not ALLOWED_HOSTS:
    raise ImproperlyConfigured('ALLOWED_HOSTS must be set in production.')


# ---------------------------------------------------------------------------
# Applications
# ---------------------------------------------------------------------------
INSTALLED_APPS = [
    # django-admin
    "unfold",
    "unfold.contrib.filters",   # better list filters
    "unfold.contrib.forms",     # better form widgets
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',

    # unbox apps
    'apps.accounts',
    'apps.videos',
    'apps.blogs',
    'apps.categories',
    'apps.moderation',
    'apps.uploads',
    'apps.media_assets',
    'apps.core',
    'apps.reviews',
    'apps.revisions',
    'apps.comments',
    'apps.notifications',
    'apps.public',

    # Third party
    'rest_framework',
    'corsheaders',
    'drf_spectacular',
    "rest_framework_simplejwt.token_blacklist",
    'django_filters',
]

MIDDLEWARE = [
    'corsheaders.middleware.CorsMiddleware',
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'backend.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'backend.wsgi.application'


# ---------------------------------------------------------------------------
# Database
# DATABASE_URL=postgres://user:password@localhost:5432/unbox  (production)
# No DATABASE_URL in dev/tests -> SQLite, as before.
# ---------------------------------------------------------------------------
if env('DATABASE_URL', default=''):
    DATABASES = {'default': env.db('DATABASE_URL')}
    # Keep connections open for a minute instead of reconnecting every request,
    # and drop dead ones (e.g. after a PostgreSQL restart).
    DATABASES['default']['CONN_MAX_AGE'] = 60
    DATABASES['default']['CONN_HEALTH_CHECKS'] = True
elif DEV:
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': BASE_DIR / 'db.sqlite3',
        }
    }
else:
    raise ImproperlyConfigured('DATABASE_URL must be set in production.')


# ---------------------------------------------------------------------------
# Cache (throttle counters, video-status cache)
# Production needs one shared cache: with per-process memory each Gunicorn
# worker counts separately, so throttles would be several times too loose.
# ---------------------------------------------------------------------------
REDIS_URL = required_in_prod('REDIS_URL')
if REDIS_URL:
    CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.redis.RedisCache',
            'LOCATION': REDIS_URL,
        }
    }


# ---------------------------------------------------------------------------
# Passwords, auth, i18n, static
# ---------------------------------------------------------------------------
AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

AUTH_USER_MODEL = 'accounts.User'

LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'UTC'
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"


# ---------------------------------------------------------------------------
# HTTPS and cookies (production only)
# Nginx terminates HTTPS and passes X-Forwarded-Proto to Django.
# ---------------------------------------------------------------------------
if not DEBUG:
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    # Start small (5 minutes). Raise it only after HTTPS has been
    # stable for a while, because browsers remember it.
    SECURE_HSTS_SECONDS = env.int('SECURE_HSTS_SECONDS', default=0)
    # Nginx already redirects http -> https; turn this on only if you
    # want Django to redirect too.
    SECURE_SSL_REDIRECT = env.bool('SECURE_SSL_REDIRECT', default=False)


# ---------------------------------------------------------------------------
# REST framework
# ---------------------------------------------------------------------------
REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': [
        "apps.accounts.authentication.CookieJWTAuthentication",
    ],
    'DEFAULT_PERMISSION_CLASSES': [
        "rest_framework.permissions.IsAuthenticated",
    ],
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    # per-IP limits for public endpoints (counts kept in the cache)
    'DEFAULT_THROTTLE_RATES': {
        'signup': '5/hour',
        'account_email': '5/hour',
        'public': '300/minute',
        'login' : '10/minute',
    },
    # Production: exactly one proxy (Nginx) sits in front. DRF then trusts only
    # the address Nginx appended to X-Forwarded-For, so clients cannot dodge
    # throttles by sending a fake header.
    'NUM_PROXIES': None if DEV else 1,
    'EXCEPTION_HANDLER': 'apps.core.exceptions.api_exception_handler',
}

SPECTACULAR_SETTINGS = {
    "TITLE": "Unbox API",
    "DESCRIPTION": "API documentation for the Unbox platform.",
    "VERSION": "1.0.0",
}

API_DOCS_ENABLED = env.bool('API_DOCS_ENABLED',default=DEBUG)


# ---------------------------------------------------------------------------
# Auth cookies and JWT
# ---------------------------------------------------------------------------
# Unique cookie names so other apps on localhost / a shared parent domain
# can't collide with them.
AUTH_COOKIE_ACCESS = 'unbox_access'
AUTH_COOKIE_REFRESH = 'unbox_refresh'

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=15),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=7),
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
}


# ---------------------------------------------------------------------------
# CORS / CSRF  (production: https://studio.<domain>)
# ---------------------------------------------------------------------------
CORS_ALLOWED_ORIGINS = env.list('CORS_ALLOWED_ORIGINS', default=[])
CSRF_TRUSTED_ORIGINS = env.list('CSRF_TRUSTED_ORIGINS', default=[])
CORS_ALLOW_CREDENTIALS = env.bool('CORS_ALLOW_CREDENTIALS', default=True)

if not DEV:
    if not CORS_ALLOWED_ORIGINS:
        raise ImproperlyConfigured('CORS_ALLOWED_ORIGINS must be set in production.')
    if not CSRF_TRUSTED_ORIGINS:
        raise ImproperlyConfigured('CSRF_TRUSTED_ORIGINS must be set in production.')


# ---------------------------------------------------------------------------
# AWS (S3 uploads, CloudFront, MediaConvert)
# Leave the keys empty on the server: the EC2 instance role is used instead.
# ---------------------------------------------------------------------------
AWS_ACCESS_KEY_ID = env('AWS_ACCESS_KEY_ID', default='')
AWS_SECRET_ACCESS_KEY = env('AWS_SECRET_ACCESS_KEY', default='')
AWS_S3_REGION = required_in_prod('AWS_S3_REGION')
AWS_S3_BUCKET = required_in_prod('AWS_S3_BUCKET')

# CloudFront domain
MEDIA_CDN_URL = required_in_prod('MEDIA_CDN_URL').rstrip('/')

# How long a presigned upload form stays valid
MEDIA_UPLOAD_URL_EXPIRY_SECONDS = 600

# Images
MEDIA_MAX_IMAGE_BYTES = 10 * 1024 * 1024  # 10 MB
MEDIA_ALLOWED_IMAGE_TYPES = {
    'image/jpeg': 'jpg',
    'image/png': 'png',
    'image/webp': 'webp',
}
# generated versions: name -> max width in pixels (WebP)
MEDIA_IMAGE_VARIANTS = {
    'thumb': 400,
    'large': 1600,
}

# Embedded videos: check links exist via each platform's oEmbed lookup.
# Turn off for offline development or automated tests.
VIDEO_EMBED_CHECK = os.getenv('VIDEO_EMBED_CHECK', 'True') == 'True'

# Meta versions its Graph API; update here when Meta retires this version.
INSTAGRAM_OEMBED_URL = os.getenv(
    'INSTAGRAM_OEMBED_URL',
    'https://graph.facebook.com/v26.0/instagram_oembed',
)
# Optional. Meta now allows tokenless oEmbed for public posts; set a token here
# only if Meta's lookup starts rejecting requests without one.
INSTAGRAM_OEMBED_ACCESS_TOKEN = os.getenv('INSTAGRAM_OEMBED_ACCESS_TOKEN', '')

# videos (multipart upload straight to S3)
MEDIA_MAX_VIDEO_BYTES = 500 * 1024 * 1024   # 500 MB
MEDIA_ALLOWED_VIDEO_TYPES = {
    'video/mp4': 'mp4',
    'video/quicktime': 'mov',   # iPhone recordings
}
MEDIA_VIDEO_PART_SIZE = 10 * 1024 * 1024    # 10 MB (S3 minimum is 5 MB)
MEDIA_VIDEO_PART_URL_EXPIRY_SECONDS = 3600  # 1 hour per signed part URL

# MediaConvert (video processing)
MEDIACONVERT_ROLE_ARN = required_in_prod('MEDIACONVERT_ROLE_ARN')
MEDIA_VIDEO_STATUS_CHECK_SECONDS = 15  # at most one AWS check per asset per 15 s

# CloudFront
CLOUDFRONT_DISTRIBUTION_ID = required_in_prod('CLOUDFRONT_DISTRIBUTION_ID')
MEDIA_PREVIEW_URL_EXPIRY_SECONDS = 3600   # signed links for unpublished videos


# ---------------------------------------------------------------------------
# Email (Resend via django-anymail)
# ---------------------------------------------------------------------------
RESEND_API_KEY = required_in_prod('RESEND_API_KEY')

if RESEND_API_KEY:
    MAILERS = {
        'default': {
            'BACKEND': 'anymail.backends.resend.EmailBackend',
        },
    }
    # Anymail reads its credentials from its own setting
    ANYMAIL = {'RESEND_API_KEY': RESEND_API_KEY}
else:
    # no key (dev, tests): print emails in the runserver terminal instead
    MAILERS = {
        'default': {
            'BACKEND': 'django.core.mail.backends.console.EmailBackend',
        },
    }

DEFAULT_FROM_EMAIL = required_in_prod(
    'DEFAULT_FROM_EMAIL', dev_default='Unbox <onboarding@resend.dev>'
)


# ---------------------------------------------------------------------------
# Site URLs, public site key, revalidation
# ---------------------------------------------------------------------------
DASHBOARD_URL = required_in_prod('DASHBOARD_URL', dev_default='http://localhost:5173').rstrip('/')
PUBLIC_SITE_URL = required_in_prod('PUBLIC_SITE_URL', dev_default='http://localhost:3000')

PUBLIC_SITE_API_KEY = required_in_prod('PUBLIC_SITE_API_KEY')

PUBLIC_SITE_REVALIDATE_URL = required_in_prod('PUBLIC_SITE_REVALIDATE_URL')
PUBLIC_SITE_REVALIDATE_SECRET = required_in_prod('PUBLIC_SITE_REVALIDATE_SECRET')
# Wait a moment so a publish's file copy can finish before the site re-renders.
PUBLIC_SITE_REVALIDATE_DELAY = float(os.getenv('PUBLIC_SITE_REVALIDATE_DELAY', '3'))


# ---------------------------------------------------------------------------
# Admin look
# ---------------------------------------------------------------------------
UNFOLD = {
    "SITE_TITLE": "Unbox admin",
    "SITE_HEADER": "Unbox",
    "SITE_URL": PUBLIC_SITE_URL,
    "SHOW_HISTORY": True,
    "ENVIRONMENT": "apps.core.admin_env.environment_label",
    "SIDEBAR": {
        "show_search": True,
        "show_all_applications": True,
    },
}


# ---------------------------------------------------------------------------
# Logging: everything to the console, which systemd/journald captures.
# Without this, production 500 errors leave no trace.
# ---------------------------------------------------------------------------
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'plain': {'format': '%(asctime)s %(levelname)s %(name)s: %(message)s'},
    },
    'handlers': {
        'console': {'class': 'logging.StreamHandler', 'formatter': 'plain'},
    },
     'root': {
        'handlers': ['console'],
        'level': env('LOG_LEVEL', default='INFO'),
    },
    'loggers': {
        # 4xx responses are normal traffic (Nginx logs them too); keep only 5xx.
        'django.request': {'level': 'ERROR'},
    },
}