from rest_framework import serializers

from apps.categories.models import Category
from apps.categories.serializers import CategorySummarySerializer
from apps.core.sanitize import rich_text_is_empty, sanitize_rich_text
from apps.media_assets.models import Media_asset
from apps.media_assets.serializers import MediaImageSummarySerializer
from apps.media_assets.validators import validate_image_asset
from apps.notifications.services import FIELD_LABELS
from apps.videos.embeds import EmbedError, build_player_url, parse_embed_url, verify_embed

from . import services
from .models import Revision


# ── input: the same field names and checks as editing the live item ──

class _RevisionInputSerializer(serializers.Serializer):
    category = serializers.PrimaryKeyRelatedField(queryset=Category.objects.all(), required=False, allow_null=True)

    def _request(self):
        return self.context.get('request')


class BlogRevisionInputSerializer(_RevisionInputSerializer):
    title = serializers.CharField(max_length=300, required=False)
    content = serializers.CharField(required=False)
    excerpt = serializers.CharField(max_length=300, required=False, allow_blank=True)
    cover_image = serializers.PrimaryKeyRelatedField(
        queryset=Media_asset.objects.all(), required=False, allow_null=True,
    )

    def validate_title(self, value):
        return value.strip()

    def validate_excerpt(self, value):
        return value.strip()

    def validate_content(self, value):
        cleaned = sanitize_rich_text(value)
        if rich_text_is_empty(cleaned):
            raise serializers.ValidationError('Content cannot be empty.')
        return cleaned

    def validate_cover_image(self, value):
        return validate_image_asset(value, self._request(), label='Cover image')


class VideoRevisionInputSerializer(_RevisionInputSerializer):
    title = serializers.CharField(max_length=200, required=False)
    description = serializers.CharField(max_length=5000, required=False, allow_blank=True)
    thumbnail = serializers.PrimaryKeyRelatedField(
        queryset=Media_asset.objects.all(), required=False, allow_null=True,
    )
    source_url = serializers.CharField(max_length=1000, required=False, allow_blank=True)
    # only null: drop the proposed new file (a new one comes through the upload)
    media_asset = serializers.UUIDField(required=False, allow_null=True)

    def validate_title(self, value):
        return value.strip()

    def validate_media_asset(self, value):
        if value is not None:
            raise serializers.ValidationError('Upload a new file to change it. Send null to remove it.')
        return value

    def validate_description(self, value):
        return value.strip()

    def validate_thumbnail(self, value):
        return validate_image_asset(value, self._request(), label='thumbnail')

    def validate(self, attrs):
        video = self.context['item']
        revision = self.context.get('revision')

        if 'source_url' not in attrs:
            return attrs
        if video.source_type != video.SourceType.EMBED:
            raise serializers.ValidationError({'source_url': 'A link is only used for embedded videos.'})

        url = (attrs['source_url'] or '').strip()
        if not url:
            raise serializers.ValidationError({'source_url': "A published video's link can be replaced but not removed."})

        # a link already checked (the live one, or the one proposed) isn't checked again
        known = [video]
        if revision is not None and 'source_url' in revision.changed_fields:
            known.append(revision)
        for source in known:
            if url == source.source_url:
                attrs.update(source_url=url, provider=source.provider, external_id=source.external_id)
                return attrs

        # the existing embed checks, only for a new link
        try:
            parsed = parse_embed_url(url)
            verify_embed(parsed)
        except EmbedError as error:
            raise serializers.ValidationError({'source_url': str(error)})

        attrs['source_url'] = parsed.canonical_url
        attrs['provider'] = parsed.provider
        attrs['external_id'] = parsed.external_id
        return attrs


def input_serializer_for(item):
    return BlogRevisionInputSerializer if services.kind_of(item) == 'blog' else VideoRevisionInputSerializer


# ── output ──

def _file_summary(asset, file_url):
    """A video file's state, with playable links once it's ready."""
    if asset is None:
        return None
    ready = asset.status == Media_asset.Status.READY
    return {
        'id': str(asset.id),
        'status': asset.status,
        'failure_reason': asset.failure_reason,
        'file_name': asset.file_name,
        'duration': asset.duration,
        'width': asset.width,
        'height': asset.height,
        'mp4_url': file_url(asset, 'mp4') if ready else None,
        'poster_url': file_url(asset, 'poster') if ready else None,
    }


class RevisionSerializer(serializers.ModelSerializer):
    """
    A revision with its proposed values (under the live field names, so the
    edit form can load them) and a diff: each changed field, old and new.
    """

    kind = serializers.CharField(read_only=True)
    item = serializers.SerializerMethodField()
    author_name = serializers.CharField(source='author.name', read_only=True)
    values = serializers.SerializerMethodField()
    media = serializers.SerializerMethodField()
    diff = serializers.SerializerMethodField()

    class Meta:
        model = Revision
        fields = [
            'id', 'kind', 'item', 'author', 'author_name', 'status',
            'values', 'changed_fields', 'media', 'diff',
            'submitted_at', 'edited_after_submission_at', 'reviewed_at', 'reviewed_by',
            'rejection_reason', 'created_at', 'updated_at',
        ]
        read_only_fields = fields

    # helpers

    def _video_serializer(self):
        from apps.videos.serializers import VideoSerializer
        return VideoSerializer(context=self.context)

    def _image(self, asset):
        return MediaImageSummarySerializer(asset).data if asset else None

    def _category(self, category):
        return CategorySummarySerializer(category).data if category else None

    def _display(self, obj, field, source):
        """How a field's value is shown, read from the live item or the revision."""
        attr = services.FIELDS[obj.kind][field]
        from_revision = source is obj
        if attr == 'category':
            return self._category(source.category)
        if attr == 'image':
            return self._image(source.image if from_revision else getattr(source, field))
        if attr == 'source_url':
            provider = source.provider
            external_id = source.external_id
            return {'url': source.source_url, 'player_url': build_player_url(provider, external_id) if provider else ''}
        return getattr(source, attr if from_revision else field)

    # fields

    def get_item(self, obj):
        item = obj.item
        return {
            'id': str(item.pk),
            'title': item.title,
            'slug': item.slug,
            'status': item.status,
            'contributor_name': item.contributor.name,
            'source_type': getattr(item, 'source_type', None),
        }

    def get_values(self, obj):
        """
        What the item would be: the proposed value for each changed field, the
        live value for the rest (so the form always starts from what's live).
        """
        item = obj.item
        changed = set(obj.changed_fields)
        image_field = services.IMAGE_FIELD[obj.kind]
        values = {}
        for field, attr in services.editable_fields(item).items():
            proposed = field in changed
            if attr in services.RELATIONS:
                related_id = getattr(obj, f'{attr}_id') if proposed else getattr(item, f'{field}_id')
                values[field] = str(related_id) if related_id else None
            else:
                values[field] = getattr(obj, attr) if proposed else getattr(item, field)
        values['category_detail'] = self._category(obj.category if 'category' in changed else item.category)
        values[f'{image_field}_detail'] = self._image(obj.image if image_field in changed else getattr(item, image_field))
        if obj.kind == 'video':
            source = obj if 'source_url' in changed else item
            values['provider'] = source.provider
            values['external_id'] = source.external_id
            values['player_url'] = build_player_url(source.provider, source.external_id) if source.provider else ''
        return values

    def get_media(self, obj):
        """The proposed new video file (uploads only), or null."""
        return _file_summary(obj.media_asset, self._video_serializer()._file_url)

    def get_diff(self, obj):
        if obj.status in (Revision.Status.APPROVED, Revision.Status.WITHDRAWN):
            return []   # closed: what changed is in the item's activity history
        item = obj.item
        diff = []
        for field in obj.changed_fields:
            if field == 'media_asset':
                if obj.media_asset is None:
                    continue   # an approved revision no longer holds its file
                diff.append({
                    'field': 'media_asset',
                    'label': FIELD_LABELS['media_asset'],
                    'old': self._video_serializer().get_media(item),
                    'new': self.get_media(obj),
                })
                continue
            if field not in services.FIELDS[obj.kind]:
                continue
            diff.append({
                'field': field,
                'label': FIELD_LABELS.get(field, field),
                'old': self._display(obj, field, item),
                'new': self._display(obj, field, obj),
            })
        return diff


def open_revision_summary(item, user):
    """For the item detail: its open revision ({id, status, updated_at}) as this user may see it."""
    revisions = getattr(item, 'open_revisions', None)
    if revisions is None:
        revisions = list(item.revisions.filter(status__in=Revision.OPEN_STATUSES))
    revision = revisions[0] if revisions else None
    if revision is None or user is None or not services.can_view(user, revision):
        return None
    return {'id': str(revision.id), 'status': revision.status, 'updated_at': revision.updated_at}
