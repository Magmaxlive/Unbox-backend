import os
from io import BytesIO
import math
import uuid
import logging
from decimal import Decimal
from django.core.cache import cache
from . import transcoding

from django.conf import settings
from django.utils import timezone
from PIL import Image, ImageOps, UnidentifiedImageError
from rest_framework.exceptions import ValidationError
from django.db import transaction
from botocore.exceptions import ClientError
import contextvars
from contextlib import contextmanager

from . import storage
from .models import Media_asset

logger = logging.getLogger(__name__)

Status = Media_asset.Status

# Pillow format name -> the MIME type we accept for it
PILLOW_FORMAT_TO_MIME = {
    'JPEG': 'image/jpeg',
    'PNG': 'image/png',
    'WEBP': 'image/webp',
}

# Protects against "decompression bombs": small files that decode into
# enormous images. Checked from the header, before decoding.
MAX_IMAGE_PIXELS = 50_000_000
Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS

WEBP_QUALITY = 82


class ImageProcessingError(Exception):
    """The uploaded file is unusable. The message is shown to the uploader."""


# ── keys and names ──

def build_original_key(asset_id, extension, when=None):
    """originals/2026/11/<uuid>.jpg: unguessable, never collides, never uses the user's filename."""
    when = when or timezone.now()
    return f'{storage.ORIGINALS_PREFIX}{when:%Y/%m}/{asset_id}.{extension}'


def build_variant_key(asset, variant_name):
    """originals/2026/11/<uuid>.jpg -> public/2026/11/<uuid>-<variant>.webp"""
    base = asset.storage_key.replace(storage.ORIGINALS_PREFIX, storage.PUBLIC_PREFIX, 1)
    base = base.rsplit('.', 1)[0]
    return f'{base}-{variant_name}.webp'


def clean_display_name(file_name):
    """Keep only the base name (no client paths), trimmed to fit the field."""
    name = os.path.basename((file_name or '').replace('\\', '/')).strip()
    return (name or 'upload')[:255]


# ── step 1: request an upload ──

def create_image_upload(user, file_name, mime_type, file_size):
    """
    Create a Media_asset in 'uploading' state and a presigned form for the browser.
    Type and size were validated by the serializer; S3 enforces them again.
    Returns (asset, presigned) where presigned = {"url": ..., "fields": {...}}.
    """
    extension = settings.MEDIA_ALLOWED_IMAGE_TYPES[mime_type]

    asset = Media_asset(
        uploaded_by=user,
        file_name=clean_display_name(file_name),
        file_size=file_size,
        mime_type=mime_type,
        media_type=Media_asset.MediaType.IMAGE,
        status=Status.UPLOADING,
        bucket_name=storage.get_bucket_name(),
    )
    # the id is generated on instantiation, so the key can use it before saving
    asset.storage_key = build_original_key(asset.id, extension)
    asset.save()

    presigned = storage.create_presigned_upload(
        key=asset.storage_key,
        content_type=mime_type,
        # the size the browser claimed (already <= the configured maximum):
        # S3 refuses anything larger than what was declared
        max_bytes=file_size,
    )

    return asset, presigned


# ── step 2: verify and process ──

def _open_verified_image(data, expected_mime):
    """Open the bytes as an image, proving it's genuine and of the declared type."""
    try:
        # verify() checks integrity but leaves the image unusable, so reopen after
        with Image.open(BytesIO(data)) as probe:
            probe.verify()

        image = Image.open(BytesIO(data))

        # dimensions come from the header: refuse huge images before decoding
        if image.width * image.height > MAX_IMAGE_PIXELS:
            raise ImageProcessingError('The image dimensions are too large.')

        image.load()
    except ImageProcessingError:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, SyntaxError, ValueError) as error:
        raise ImageProcessingError('The file is not a valid image.') from error

    actual_mime = PILLOW_FORMAT_TO_MIME.get(image.format)
    if actual_mime != expected_mime:
        raise ImageProcessingError('The file type does not match its contents.')

    return image


def _prepare_for_web(image):
    """
    Apply EXIF rotation (phone photos), keep the colour profile, and convert to
    a mode WebP supports. EXIF itself is not carried over (privacy: GPS etc.).
    """
    icc_profile = image.info.get('icc_profile')

    image = ImageOps.exif_transpose(image)

    has_transparency = (
        image.mode in ('RGBA', 'LA')
        or (image.mode == 'P' and 'transparency' in image.info)
    )
    if has_transparency:
        image = image.convert('RGBA')
    elif image.mode != 'RGB':
        image = image.convert('RGB')

    return image, icc_profile


def _render_webp(image, max_width, icc_profile):
    """Resize down to max_width (never up) and encode as WebP."""
    if image.width > max_width:
        new_height = max(1, round(image.height * max_width / image.width))
        image = image.resize((max_width, new_height), Image.Resampling.LANCZOS)

    buffer = BytesIO()
    save_options = {'format': 'WEBP', 'quality': WEBP_QUALITY, 'method': 4}
    if icc_profile:
        save_options['icc_profile'] = icc_profile
    image.save(buffer, **save_options)

    return buffer.getvalue(), image.width, image.height


def complete_image_upload(asset):
    """
    Verify the uploaded original and generate the public WebP versions.
    Safe to call repeatedly: only one call does the work.
    """
    # Claim the work: only an 'uploading' asset moves to 'processing'.
    claimed = Media_asset.objects.filter(
        pk=asset.pk, status=Status.UPLOADING,
    ).update(status=Status.PROCESSING)

    if not claimed:
        asset.refresh_from_db()
        if asset.status == Status.READY:
            return asset
        if asset.status == Status.FAILED:
            raise ValidationError({'detail': asset.failure_reason or 'This upload failed. Please upload the image again.'})
        raise ValidationError({'detail': 'This upload is already being processed.'})

    asset.refresh_from_db()

    info = storage.get_object_info(asset.storage_key)
    if info is None:
        # not uploaded yet: allow the client to finish the upload and retry
        Media_asset.objects.filter(pk=asset.pk).update(status=Status.UPLOADING)
        raise ValidationError({'detail': 'The file has not been uploaded yet.'})

    uploaded_keys = []
    try:
        size_limit = min(asset.file_size, settings.MEDIA_MAX_IMAGE_BYTES)
        if info['size'] > size_limit:
            raise ImageProcessingError('The uploaded file is larger than declared.')

        data = storage.read_object(asset.storage_key, max_bytes=settings.MEDIA_MAX_IMAGE_BYTES)
        image = _open_verified_image(data, asset.mime_type)
        image, icc_profile = _prepare_for_web(image)

        variants = {}
        for variant_name, max_width in settings.MEDIA_IMAGE_VARIANTS.items():
            content, width, height = _render_webp(image, max_width, icc_profile)
            key = build_variant_key(asset, variant_name)
            storage.upload_bytes(key, content, 'image/webp')
            uploaded_keys.append(key)
            variants[variant_name] = {
                'key': key,
                'width': width,
                'height': height,
                'size': len(content),
            }

    except (ImageProcessingError, ValueError) as error:
        # unusable file: remove what we stored and record why
        storage.delete_objects([asset.storage_key, *uploaded_keys])
        asset.status = Status.FAILED
        asset.failure_reason = str(error)[:300]
        asset.save(update_fields=['status', 'failure_reason', 'updated_at'])
        raise ValidationError({'detail': asset.failure_reason})

    except Exception:
        # unexpected (e.g. S3 unavailable): leave it retryable
        Media_asset.objects.filter(pk=asset.pk).update(status=Status.UPLOADING)
        raise

    # dimensions after EXIF rotation, i.e. as displayed
    asset.width = image.width
    asset.height = image.height
    asset.file_size = info['size']
    asset.variants = variants
    asset.status = Status.READY
    asset.failure_reason = ''
    asset.save(update_fields=[
        'width', 'height', 'file_size', 'variants', 'status', 'failure_reason', 'updated_at',
    ])

    return asset


# MP4/MOV files are made of "boxes": bytes 4-8 name the first one.
# Modern files start with "ftyp"; some older QuickTime files with these.
MP4_MOV_FIRST_BOXES = {b'ftyp', b'moov', b'wide', b'free', b'mdat', b'skip', b'pnot'}
MIN_VIDEO_SECONDS = 1


def _looks_like_mp4_or_mov(header):
    return len(header) >= 8 and header[4:8] in MP4_MOV_FIRST_BOXES


# ── Videos: multipart uploads ──

def video_part_count(file_size):
    return max(1, math.ceil(file_size / settings.MEDIA_VIDEO_PART_SIZE))


def _video_original_key(extension):
    now = timezone.now()
    return f'originals/{now:%Y/%m}/{uuid.uuid4()}.{extension}'


def create_video_upload(user, video, file_name, file_size, mime_type, revision=None):
    """
    Start a multipart upload for `video`. The new asset is only *pending*:
    the video keeps its current file until the upload completes, so a
    cancelled or failed replacement leaves the old video in place.
    The browser then uploads parts straight to S3.
    """
    extension = settings.MEDIA_ALLOWED_VIDEO_TYPES[mime_type]
    key = _video_original_key(extension)
    upload_id = storage.create_multipart_upload(key, mime_type)

    with transaction.atomic():
        asset = Media_asset.objects.create(
            uploaded_by=user,
            bucket_name=settings.AWS_S3_BUCKET,
            storage_key=key,
            file_name=file_name,
            file_size=file_size,
            mime_type=mime_type,
            media_type=Media_asset.MediaType.VIDEO,
            status=Media_asset.Status.UPLOADING,
            multipart_upload_id=upload_id,
        )

        # a newer upload supersedes an unfinished one (that asset becomes
        # unused and is removed later by cleanup_media)
        if revision is not None:
            # the author's proposed changes: the file belongs to the revision
            # only, and goes live when an admin approves it
            from apps.revisions.services import note_new_file
            revision.media_asset = asset
            note_new_file(revision, user)
        else:
            video.pending_media_asset = asset
            video.save(update_fields=['pending_media_asset', 'updated_at'])

    return asset


def sign_video_parts(asset, part_numbers):
    part_count = video_part_count(asset.file_size)
    if any(not 1 <= number <= part_count for number in part_numbers):
        raise ValidationError({'part_numbers': f'Part numbers must be between 1 and {part_count}.'})

    return [
        {
            'part_number': number,
            'url': storage.presign_upload_part(
                asset.storage_key,
                asset.multipart_upload_id,
                number,
                settings.MEDIA_VIDEO_PART_URL_EXPIRY_SECONDS,
            ),
        }
        for number in part_numbers
    ]


def _clear_pending(asset):
    """Forget this upload on its video or revision. The video's current file is untouched."""
    from apps.revisions.models import Revision
    from apps.videos.models import Video   # avoid importing videos at load time
    from apps.revisions.services import compute_changed_fields
    Video.objects.filter(pending_media_asset=asset).update(pending_media_asset=None)
    for revision in Revision.objects.filter(media_asset=asset).select_related('video'):
        revision.media_asset = None
        revision.changed_fields = compute_changed_fields(revision)
        revision.save(update_fields=['media_asset', 'changed_fields', 'updated_at'])


def _attach_where_no_ready_file(asset):
    """
    The upload is complete and checked. A video with no file, or whose file
    isn't ready, takes it at once (nothing playable is lost). A video whose
    file is ready keeps it: the upload stays in pending_media_asset while it
    processes, and swap_in_replacements() puts it in place when it's ready,
    so the current video stays live meanwhile.

    .update() (no signals) is fine here: a video without a ready file can't
    be published, so the public site has nothing to refresh. The replaced
    asset becomes unused and is removed later by cleanup_media.
    """
    from apps.videos.models import Video
    Video.objects.filter(pending_media_asset=asset).exclude(
        media_asset__status=Media_asset.Status.READY,
    ).update(
        media_asset=asset,
        pending_media_asset=None,
        duration=None,
        updated_at=timezone.now(),
    )


def _fail_video_upload(asset, reason):
    if asset.multipart_upload_id:
        storage.abort_multipart_upload(asset.storage_key, asset.multipart_upload_id)

    asset.status = Media_asset.Status.FAILED
    asset.failure_reason = reason
    asset.multipart_upload_id = ''
    asset.save(update_fields=['status', 'failure_reason', 'multipart_upload_id', 'updated_at'])

    _clear_pending(asset)


def complete_video_upload(asset, parts):
    """
    Join the parts, verify the file size, and hand the video to processing.
    Safe against double completion: the asset is claimed first.
    """
    part_count = video_part_count(asset.file_size)
    numbers = sorted(part['part_number'] for part in parts)
    if numbers != list(range(1, part_count + 1)):
        raise ValidationError({'parts': f'All {part_count} parts are needed to finish this upload.'})

    # claim: only one request can move it out of "uploading"
    claimed = Media_asset.objects.filter(
        pk=asset.pk,
        status=Media_asset.Status.UPLOADING,
    ).update(status=Media_asset.Status.PROCESSING)
    if not claimed:
        raise ValidationError({'detail': 'This upload is no longer in progress.'})
    asset.refresh_from_db()

    try:
        storage.complete_multipart_upload(
            asset.storage_key,
            asset.multipart_upload_id,
            sorted(parts, key=lambda part: part['part_number']),
        )
    except ClientError:
        _fail_video_upload(asset, 'The upload could not be completed.')
        raise ValidationError({'detail': 'The upload could not be completed. Please upload the video again.'})

    actual_size = storage.get_object_size(asset.storage_key)
    if actual_size != asset.file_size:
        storage.delete_objects([asset.storage_key])
        asset.multipart_upload_id = ''
        _fail_video_upload(asset, 'The uploaded file did not match the expected size.')
        raise ValidationError({'detail': 'The uploaded file did not match the expected size. Please upload it again.'})

    asset.multipart_upload_id = ''
    asset.save(update_fields=['multipart_upload_id', 'updated_at'])

    # a renamed image or document is refused before we pay for processing
    if not _looks_like_mp4_or_mov(storage.read_object_start(asset.storage_key)):
        storage.delete_objects([asset.storage_key])
        asset.multipart_upload_id = ''
        _fail_video_upload(asset, "This file isn't an MP4 or MOV video.")
        raise ValidationError({'detail': "This file isn't an MP4 or MOV video. Please upload a different file."})

    _attach_where_no_ready_file(asset)
    start_video_processing(asset)

    return asset


def abort_video_upload(asset):
    _fail_video_upload(asset, 'Upload cancelled.')



# ── Videos: processing (MediaConvert) ──

PROCESSING_FAILED_REASON = "We couldn't process this video. Make sure it's a valid MP4 or MOV file."


def start_video_processing(asset):
    """
    Start the MediaConvert job. If AWS can't start it right now, the asset
    stays "processing" without a job id and the next status check retries.
    """
    try:
        job_id = transcoding.create_job(asset)
    except ClientError:
        logger.exception('Could not start MediaConvert job for asset %s', asset.pk)
        return asset

    asset.processing_job_id = job_id
    asset.save(update_fields=['processing_job_id', 'updated_at'])
    return asset


def _fail_processed_video(asset, reason, extra_keys=()):
    """Mark failed and delete the original plus any outputs."""
    storage.delete_objects([asset.storage_key, *extra_keys])
    asset.status = Media_asset.Status.FAILED
    asset.failure_reason = reason
    asset.save(update_fields=['status', 'failure_reason', 'duration', 'updated_at'])

    from apps.notifications.services import notify_video_failed

    # the video's only file: tell its contributor why it failed
    for video in asset.videos.all():
        notify_video_failed(video, reason)

    # a replacement: the current file stays in place, and the failed asset
    # stays pending so the dashboard can show why. Tell whoever uploaded it.
    for video in asset.pending_videos.all():
        notify_video_failed(video, reason, recipient=asset.uploaded_by, replacement=True)

    # a new file proposed in a revision: the live video is untouched. The failed
    # asset stays on the revision so the form can show why.
    for revision in asset.revisions.select_related('video'):
        notify_video_failed(revision.video, reason, recipient=asset.uploaded_by, replacement=True)


def _finish_video_processing(asset, job):
    from apps.videos.models import Video   # avoid importing videos at load time

    output = job['OutputGroupDetails'][0]['OutputDetails'][0]   # the MP4 (first output)
    duration = (Decimal(output.get('DurationInMs', 0)) / 1000).quantize(Decimal('0.01'))
    video_details = output.get('VideoDetails', {})

    mp4_key = transcoding.mp4_key(asset)
    poster_candidates = transcoding.poster_keys(asset)
    poster_key = next((key for key in poster_candidates if storage.get_object_size(key)), '')

    asset.duration = duration

    # a still image or broken file can come out as a near-zero-length "video"
    if duration < MIN_VIDEO_SECONDS or not video_details.get('WidthInPx'):
        _fail_processed_video(
            asset,
            PROCESSING_FAILED_REASON,
            extra_keys=[mp4_key, *poster_candidates],
        )
        return asset

    if duration > Video.MAX_DURATION_SECONDS:
        _fail_processed_video(
            asset,
            f'Videos must be {Video.MAX_DURATION_SECONDS} seconds or shorter. '
            f'This one is {round(duration)} seconds.',
            extra_keys=[mp4_key, *poster_candidates],
        )
        return asset

    with transaction.atomic():
        asset.status = Media_asset.Status.READY
        asset.width = video_details.get('WidthInPx')
        asset.height = video_details.get('HeightInPx')
        asset.variants = {'mp4': mp4_key, 'poster': poster_key}
        asset.failure_reason = ''
        asset.save(update_fields=[
            'status', 'width', 'height', 'duration', 'variants', 'failure_reason', 'updated_at',
        ])

        # the displayed length on every video using this file
        asset.videos.update(duration=duration)

    # replacements waiting for this file go in now (each in its own
    # transaction, after the asset is safely marked ready)
    swap_in_replacements(asset)

    return asset


def _record_file_replaced(video, actor, edited_in_review=False):
    """
    Same rule as other edits: logged, and the author told, when someone else
    did it; an author's own change is logged only while the video is in review.
    """
    from apps.moderation.models import ContentActivity
    from apps.moderation.rules import is_author
    from apps.notifications.services import notify_edited

    if edited_in_review:
        ContentActivity.record(
            video, actor, ContentActivity.Action.EDITED,
            from_status=video.status, to_status=video.status,
            changed_fields=['media_asset'],
            note='Edited after submission: video file replaced.',
        )
        return

    if actor is None or is_author(actor, video):
        return
    ContentActivity.record(
        video,
        actor,
        ContentActivity.Action.EDITED,
        changed_fields=['media_asset'],
        note='Video file replaced.',
    )
    notify_edited(video, actor, ['media_asset'])


def install_video_file(video, asset, extra_update_fields=()):
    """
    Put a ready file in place on a video the caller has locked (select_for_update,
    inside a transaction). Published videos: the new files go public first and
    the old ones are removed after, so the public site never has a gap.
    save(), not update(): a published video must refresh the public site.
    Raises ClientError if S3 fails (the caller's transaction then rolls back).
    """
    from apps.videos.models import Video   # avoid importing videos at load time

    old = video.media_asset
    published = video.status == Video.Status.PUBLISHED

    if published:
        publish_video_files(asset)

    video.media_asset = asset
    video.duration = asset.duration
    video.save(update_fields=['media_asset', 'duration', 'updated_at', *extra_update_fields])

    if published and old is not None and old.pk != asset.pk:
        unpublish_video_files(old)


def swap_in_replacements(asset):
    """
    Put a ready replacement file in place on every video waiting for it.

    Published videos: the new files are made public first and the old ones
    removed after, so the public site never has a gap. Each video is its own
    transaction under a row lock (perform_transition locks the same row, so a
    publish or archive can't interleave). If S3 fails, that video keeps its
    current file and the replacement stays pending; process_videos retries.
    Returns how many videos were swapped.
    """
    from apps.videos.models import Video   # avoid importing videos at load time

    if asset.status != Media_asset.Status.READY:
        return 0

    swapped = 0
    waiting = list(Video.objects.filter(pending_media_asset=asset).values_list('pk', flat=True))
    for video_id in waiting:
        try:
            with transaction.atomic():
                # no select_related here: PostgreSQL refuses FOR UPDATE on the
                # nullable side of an outer join (media_asset can be null)
                video = Video.objects.select_for_update().get(pk=video_id)
                if video.pending_media_asset_id != asset.pk:
                    continue   # superseded by a newer upload meanwhile

                video.pending_media_asset = None
                # the author's new file on a video in review: the reviewer is shown it changed
                marked = video.mark_edited_after_submission(asset.uploaded_by)
                install_video_file(video, asset, ['pending_media_asset', *marked])

                _record_file_replaced(video, asset.uploaded_by, edited_in_review=bool(marked))
        except ClientError:
            logger.exception('Could not swap in video file %s for video %s', asset.pk, video_id)
            continue
        swapped += 1

    return swapped


def refresh_video_processing(asset, force=False):
    """
    Check a processing video's MediaConvert job and apply the result.
    Throttled to one AWS call per asset per MEDIA_VIDEO_STATUS_CHECK_SECONDS
    (unless force=True, used by the management command).
    """
    if asset.media_type != Media_asset.MediaType.VIDEO or asset.status != Media_asset.Status.PROCESSING:
        return asset

    if not force and not cache.add(
        f'video-processing-check:{asset.pk}', 1, settings.MEDIA_VIDEO_STATUS_CHECK_SECONDS
    ):
        return asset

    # the job never started (AWS hiccup): try again
    if not asset.processing_job_id:
        return start_video_processing(asset)

    try:
        job = transcoding.get_job(asset.processing_job_id)
    except ClientError:
        logger.exception('Could not check MediaConvert job %s', asset.processing_job_id)
        return asset

    status = job['Status']

    if status == 'COMPLETE':
        return _finish_video_processing(asset, job)

    if status in ('ERROR', 'CANCELED'):
        logger.warning(
            'MediaConvert job %s for asset %s ended %s: %s',
            asset.processing_job_id, asset.pk, status, job.get('ErrorMessage', ''),
        )
        _fail_processed_video(
            asset,
            PROCESSING_FAILED_REASON,
            extra_keys=[transcoding.mp4_key(asset), *transcoding.poster_keys(asset)],
        )

    # SUBMITTED / PROGRESSING: nothing to do yet
    return asset


# ── Videos: publishing to the CDN ──

PUBLIC_CACHE_CONTROL = 'public, max-age=3600'
VARIANT_CONTENT_TYPES = {'mp4': 'video/mp4', 'poster': 'image/jpeg'}


def publish_video_files(asset):
    """Copy the processed MP4 and poster into public/ for the CDN."""
    if asset.status != Media_asset.Status.READY:
        raise ValidationError({'media_asset': 'The video is still processing. Please try again in a moment.'})

    public_variants = {}
    for name, content_type in VARIANT_CONTENT_TYPES.items():
        key = asset.variants.get(name)
        if not key:
            continue
        public_key = f'public/{key}'
        storage.copy_object(key, public_key, content_type, PUBLIC_CACHE_CONTROL)
        public_variants[f'public_{name}'] = public_key

    asset.variants = {**asset.variants, **public_variants}
    asset.save(update_fields=['variants', 'updated_at'])


def unpublish_video_files(asset):
    """Delete the public copies and clear them from the CDN cache."""
    public_keys = [
        asset.variants.get(f'public_{name}')
        for name in VARIANT_CONTENT_TYPES
        if asset.variants.get(f'public_{name}')
    ]
    if not public_keys:
        return

    storage.delete_objects(public_keys)
    # one wildcard path per video (CloudFront counts it as one path)
    queue_cdn_invalidation([f'public/{transcoding.output_prefix(asset)}*'])

    asset.variants = {
        name: key for name, key in asset.variants.items()
        if not name.startswith('public_')
    }
    asset.save(update_fields=['variants', 'updated_at'])


# ── CDN invalidations: after commit, batched during bulk actions ──

_cdn_batch = contextvars.ContextVar('cdn_invalidation_batch',default=None)

def _invalidate_now(keys):
    """Best effort: the files are already gone; a stale cache expires within an hour."""
    if not keys:
        return
    try:
        storage.invalidate_cdn(keys)
    except ClientError:
        logger.exception('CDN invalidation failed for %s',keys)


def queue_cdn_invalidation(keys):
    """Invalidate after the current transaction commits, or at the end of a batch."""
    batch = _cdn_batch.get()
    if batch is not None:
        batch.extend(keys)
        return
    transaction.on_commit(lambda:_invalidate_now(list(keys))) 


@contextmanager
def batched_cdn_invalidation():
   """Collect every invalidation inside this block and send them in one request."""
   keys = []
   token = _cdn_batch.set(keys)
   try:
       yield
   finally:
       _cdn_batch.reset(token)
       _invalidate_now(keys)

# ── Images: where they're used, and deleting them ──

# (app label, model, image field) for every place live content uses an image.
# Open revisions can propose an image too: see open_revisions_using().
IMAGE_USES = (
    ('blogs', 'Blog', 'cover_image'),
    ('videos', 'Video', 'thumbnail'),
)


def _image_use_models():
    from django.apps import apps   # avoid importing content apps at load time
    return [(apps.get_model(app, model), field) for app, model, field in IMAGE_USES]


def image_usage(asset):
    """Every item using this image: [(item, field), ...], newest first per kind."""
    uses = []
    for model, field in _image_use_models():
        items = model.objects.filter(**{field: asset}).order_by('-updated_at')
        uses.extend((item, field) for item in items)
    return uses


def open_revisions_using(asset):
    """Open revisions proposing this image."""
    from apps.revisions.models import Revision
    return Revision.objects.filter(image=asset, status__in=Revision.OPEN_STATUSES).select_related('blog', 'video')


def image_file_keys(asset):
    """The original plus every generated WebP version."""
    variant_keys = [
        variant['key'] for variant in (asset.variants or {}).values()
        if isinstance(variant, dict) and variant.get('key')
    ]
    return [asset.storage_key, *variant_keys], variant_keys


def _delete_image_files(keys, public_keys):
    """
    Runs after commit. Best effort: the row is already gone, so a failure only
    leaves orphan files (logged). The CDN caches images for a year (their keys
    never change), so the public copies are invalidated too.
    """
    try:
        storage.delete_objects(keys)
    except ClientError:
        logger.exception('Could not delete image files %s', keys)
    _invalidate_now(public_keys)


def delete_image(asset, actor):
    """
    Delete an image from the media library. Every blog and video using it
    loses it (saved one by one, so published items refresh the public site)
    and keeps its status; each is logged, and its author told (in-app) unless
    they did it. The files go after the transaction commits.
    Returns the items that lost their image.
    """
    from apps.moderation.models import ContentActivity
    from apps.notifications.services import notify_image_removed

    if asset.media_type != Media_asset.MediaType.IMAGE:
        raise ValidationError({'detail': "Only images can be deleted here. Video files are replaced from the video's page."})

    with transaction.atomic():
        locked = Media_asset.objects.select_for_update().get(pk=asset.pk)

        cleared = []
        for model, field in _image_use_models():
            # lock the items too, so an edit can't put the image back meanwhile
            for item in model.objects.select_for_update().filter(**{field: locked}):
                setattr(item, field, None)
                # an author deleting the image of their own item in review
                marked = item.mark_edited_after_submission(actor)
                item.save(update_fields=[field, 'updated_at', *marked])
                ContentActivity.record(
                    item,
                    actor,
                    ContentActivity.Action.IMAGE_REMOVED,
                    changed_fields=[field],
                    note='The image was deleted from the media library.',
                )
                notify_image_removed(item, actor)
                cleared.append(item)

        # a revision proposing this image falls back to the live item's image
        # (the change is dropped, rather than becoming "remove the image")
        from apps.revisions.models import Revision
        from apps.revisions.services import IMAGE_FIELD, compute_changed_fields
        for revision in Revision.objects.select_for_update().filter(image=locked, status__in=Revision.OPEN_STATUSES):
            item = revision.item
            item.refresh_from_db()
            revision.image_id = getattr(item, f'{IMAGE_FIELD[revision.kind]}_id')
            revision.changed_fields = compute_changed_fields(revision, item)
            revision.save(update_fields=['image', 'changed_fields', 'updated_at'])
            ContentActivity.record(
                item, actor, ContentActivity.Action.IMAGE_REMOVED,
                from_status=item.status, to_status=item.status,
                changed_fields=[IMAGE_FIELD[revision.kind]],
                note='The proposed image was deleted from the media library. The changes keep the current image.',
                revision=revision,
            )

        keys, public_keys = image_file_keys(locked)
        locked.delete()
        transaction.on_commit(lambda: _delete_image_files(keys, public_keys))

    return cleared
