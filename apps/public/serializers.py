import re

from django.conf import settings
from django.utils.html import strip_tags
from rest_framework import serializers

from apps.blogs.models import Blog
from apps.videos.models import Video
from apps.categories.models import Category
from apps.media_assets.serializers import MediaImageSummarySerializer
from apps.videos.embeds import build_player_url

WORDS_PER_MINUTE = 200

def cdn_url(key):
    """Public CloudFront URL for a public/ key (never a signed link)."""
    if not key:
        return None
    return f"{settings.MEDIA_CDN_URL.rstrip('/')}/{key.removeprefix('public/')}"


class PublicCategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = Category
        fields = ['name','slug']

class PublicCategoryWithCountSerializer(PublicCategorySerializer):
    video_count = serializers.IntegerField(read_only=True)
    blog_count = serializers.IntegerField(read_only=True)

    class Meta(PublicCategorySerializer.Meta):
        fields = PublicCategorySerializer.Meta.fields + ['video_count','blog_count']