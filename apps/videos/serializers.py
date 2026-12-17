from rest_framework import serializers
from .models import Video
from apps.moderation.serializers import LockedRequiredFieldsMixin
from apps.media_assets.serializers import MediaImageSummarySerializer
from apps.media_assets.validators import validate_image_asset
from apps.categories.serializers import CategorySummarySerializer
from .embeds import EmbedError,build_player_url,parse_embed_url,verify_embed
from django.conf import settings
from apps.media_assets import storage
from apps.media_assets.models import Media_asset

class VideoSerializer(LockedRequiredFieldsMixin,serializers.ModelSerializer):
    category_detail = CategorySummarySerializer(source = 'category',read_only=True)
    contributor_name = serializers.CharField(source = 'contributor.name',read_only=True)
    thumbnail_detail = MediaImageSummarySerializer(source = 'thumbnail',read_only=True)
    media = serializers.SerializerMethodField()
    pending_media = serializers.SerializerMethodField()
    open_revision = serializers.SerializerMethodField()

    description = serializers.CharField(max_length=5000,allow_blank=True,required=False)
    source_url = serializers.CharField(max_length=1000,allow_blank=True,required=False)
    player_url = serializers.SerializerMethodField()

    LOCKED_REQUIRED_FIELDS = {
        'category':('category','changed'),
        'thumbnail':('thumbnail','replaced'),
        'source_url':('link','replaced')
    }

    class Meta:
        model = Video
        fields = [
            'id',
            'contributor',
            'contributor_name',
            'category',
            'category_detail',
            'title',
            'slug',
            'description',
            'source_type',
            'source_url',
            'provider',
            'external_id',
            'media_asset',
            'media',
            'pending_media',
            'open_revision',
            'thumbnail',
            'thumbnail_detail',
            'duration',
            'status',
            'submitted_at',
            'reviewed_by',
            'reviewed_at',
            'rejection_reason',
            'published_at',
            'edited_after_submission_at',
            'is_featured',
            'featured_until',
            'created_at',
            'updated_at',
            'player_url'

        ]

        read_only_fields = [
            'id',
            'contributor',
            'contributor_name',
            'category_detail',
            'thumbnail_detail',
            'slug',
            'player_url',
            # set by later steps, never by clients:
            'provider',      # V2: parsed from source_url
            'external_id',   # V2: parsed from source_url
            'media_asset',   # V3: attached by the upload flow
            'media',
            'pending_media', # a replacement file on its way
            'open_revision', # the author's proposed changes (published/archived)
            'duration',      # V4: copied from processing
            'status',
            'submitted_at',
            'reviewed_by',
            'reviewed_at',
            'rejection_reason',
            'published_at',
            'edited_after_submission_at',   # set when the author edits it in review
            'is_featured',      # admins, through /videos/featured/
            'featured_until',
            'created_at',
            'updated_at',
        ]

    def validate_description(self, value):
        return value.strip()

    def validate_thumbnail(self,value):
        return validate_image_asset(value,self.context.get('request'),label='thumbnail')

    def validate_source_type(self, value):
        if self.instance is not None and value != self.instance.source_type:
            raise serializers.ValidationError(
                "The video type can't be changed after it's created. Create a new video instead."
            )
        return value


    def _file_url(self,asset,name):
        """CDN URL once published; otherwise a temporary signed link."""
        public_key = asset.variants.get(f'public_{name}')
        if public_key:
            return f"{settings.MEDIA_CDN_URL.rstrip('/')}/{public_key.removeprefix('public/')}"

        key = asset.variants.get(name)
        if key:
            return storage.presign_get(key,settings.MEDIA_PREVIEW_URL_EXPIRY_SECONDS)
        return None

    def get_media(self, obj):
        """The uploaded file's state and playable URLs (uploads only)."""
        asset = obj.media_asset
        if obj.source_type != Video.SourceType.UPLOAD or asset is None:
            return None

        ready = asset.status == Media_asset.Status.READY
        return {
            # the dashboard compares this to spot a finished replacement upload
            'id': str(asset.id),
            'status': asset.status,
            'failure_reason': asset.failure_reason,
            'duration': asset.duration,
            'width': asset.width,
            'height': asset.height,
            'mp4_url': self._file_url(asset, 'mp4') if ready else None,
            'poster_url': self._file_url(asset, 'poster') if ready else None,
        }

    def get_pending_media(self, obj):
        """
        A replacement file on its way (uploads only). The current file stays
        until it's ready; a failed one stays here so the dashboard can say why.
        """
        asset = obj.pending_media_asset
        if obj.source_type != Video.SourceType.UPLOAD or asset is None:
            return None
        return {
            'id': str(asset.id),
            'status': asset.status,
            'failure_reason': asset.failure_reason,
            'file_name': asset.file_name,
        }

    def get_open_revision(self, obj):
        from apps.revisions.serializers import open_revision_summary
        request = self.context.get('request')
        return open_revision_summary(obj, getattr(request, 'user', None))

    def get_player_url(self,obj):
        if obj.source_type != Video.SourceType.EMBED:
            return ''
        return build_player_url(obj.provider,obj.external_id)

    def validate(self, attrs):
        # the mixin runs first: a submitted video's link can't be removed
        attrs = super().validate(attrs)
        instance = self.instance

        source_type = attrs.get(
            'source_type',
            instance.source_type if instance else None,
        )

        if source_type == Video.SourceType.UPLOAD:
            if attrs.get('source_url'):
                raise serializers.ValidationError(
                    {'source_url': 'A link is only used for embedded videos.'}
                )
            return attrs

        if source_type == Video.SourceType.EMBED and 'source_url' in attrs:
            url = (attrs['source_url'] or '').strip()

            if not url:
                # removing the link from a draft (or one sent back for changes)
                attrs['source_url'] = ''
                attrs['provider'] = ''
                attrs['external_id'] = ''
                return attrs

            # only check when the link actually changes
            if instance is None or url != instance.source_url:
                try:
                    parsed = parse_embed_url(url)
                    verify_embed(parsed)
                except EmbedError as error:
                    raise serializers.ValidationError({'source_url': str(error)})

                attrs['source_url'] = parsed.canonical_url
                attrs['provider'] = parsed.provider
                attrs['external_id'] = parsed.external_id

        return attrs