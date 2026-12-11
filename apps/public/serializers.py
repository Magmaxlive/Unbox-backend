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
        fields = ['name','slug','color_hex', 'text_color_hex','description']

class PublicCategoryWithCountSerializer(PublicCategorySerializer):
    video_count = serializers.IntegerField(read_only=True)
    blog_count = serializers.IntegerField(read_only=True)

    class Meta(PublicCategorySerializer.Meta):
        fields = PublicCategorySerializer.Meta.fields + ['video_count','blog_count']


# Videos
class PublicVideoListSerializer(serializers.ModelSerializer):
    category = PublicCategorySerializer(read_only=True)
    contributor_name = serializers.CharField(source='contributor.name',read_only=True)
    thumbnail = MediaImageSummarySerializer(read_only=True)
    summary = serializers.SerializerMethodField()
    is_vertical = serializers.SerializerMethodField()

    class Meta:
        model = Video
        fields = ['slug','title','summary','duration','source_type','provider',
                'is_vertical','thumbnail','category','contributor_name','published_at'
        ]

    def get_summary(self,obj):
        text = ' '.join(obj.description.split())
        return text if len(text) <= 200 else text[:199].rstrip() + '_'

    def get_is_vertical(self,obj):
        asset = obj.media_asset
        if obj.source_type == Video.SourceType.UPLOAD and asset and asset.width and asset.height :
            return asset.height > asset.width

        return obj.provider in ('tiktok','instagram')


class PublicVideoDetailSerializer(PublicVideoListSerializer):
    player = serializers.SerializerMethodField()

    class Meta(PublicVideoListSerializer.Meta):
        fields = PublicVideoListSerializer.Meta.fields + ['description','player','updated_at']

    def get_player(self,obj):
        if obj.source_type == Video.SourceType.EMBED:
            url = build_player_url(obj.provider,obj.external_id)
            return {'type':'embed','provider': obj.provider, 'url' : url} if url else None

        asset = obj.media_asset
        variants = (asset.variants or {}) if asset else {}
        mp4 = cdn_url(variants.get('public_mp4'))
        if not mp4:
            return None   # shouldn't happen for published uploads; the page shows a fallback
        return {
            'type' : 'file',
            'mp4_url' : mp4,
            'poster_url' : cdn_url(variants.get('public_poster')),
            'width' : asset.width,
            'height' : asset.height,
        }

# blogs

def reading_minutes(html):
    words = len(re.findall(r'\w+', strip_tags(html or '')))
    return max (1, round(words / WORDS_PER_MINUTE))

class PublicBlogListSerializer(serializers.ModelSerializer):
    category = PublicCategorySerializer(read_only=True)
    contributor_name = serializers.CharField(source='contributor.name', read_only=True)
    cover_image = MediaImageSummarySerializer(read_only=True)
    reading_minutes = serializers.SerializerMethodField()

    class Meta:
        model = Blog
        fields = [
            'slug','title','excerpt','cover_image','category',
            'contributor_name','published_at','reading_minutes'
        ]

    def get_reading_minutes(self,obj):
        return reading_minutes(obj.content)


class PublicBlogDetailSerializer(PublicBlogListSerializer):
    class Meta(PublicBlogListSerializer.Meta):
        fields = PublicBlogListSerializer.Meta.fields + ['content','updated_at']