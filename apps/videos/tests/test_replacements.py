"""
Replacing a video's file: the current file stays live until the new one is ready.
S3, MediaConvert and CloudFront are mocked.
"""

from contextlib import ExitStack
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from botocore.exceptions import ClientError
from django.core import mail
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from apps.core.tests.helpers import (
    UnboxAPITestCase, make_admin, make_super_admin, make_user, make_video, make_video_asset,
)
from apps.media_assets import transcoding
from apps.media_assets.models import Media_asset
from apps.media_assets.services import refresh_video_processing
from apps.moderation.models import ContentActivity
from apps.notifications.models import Notification

Status = Media_asset.Status
MB = 1024 * 1024


def complete_job(seconds=42):
    return {
        'Status': 'COMPLETE',
        'OutputGroupDetails': [{'OutputDetails': [{
            'DurationInMs': seconds * 1000,
            'VideoDetails': {'WidthInPx': 1080, 'HeightInPx': 1920},
        }]}],
    }


class ReplacementTestCase(UnboxAPITestCase):

    def setUp(self):
        super().setUp()
        self.author = make_user()
        self.admin = make_admin()

    def aws(self, job=None, copy_error=None):
        """Mock every AWS call used by the replacement flow; returns the mocks."""
        stack = ExitStack()
        self.addCleanup(stack.close)
        mocks = mock.Mock()   # parent: records the order of S3 calls
        for name in ('copy_object', 'delete_objects', 'get_object_size', 'invalidate_cdn',
                     'create_multipart_upload', 'complete_multipart_upload', 'read_object_start',
                     'presign_get'):
            mocks.attach_mock(stack.enter_context(mock.patch(f'apps.media_assets.storage.{name}')), name)
        mocks.get_object_size.return_value = 5 * MB
        mocks.presign_get.return_value = 'https://signed.example.test/preview'
        mocks.create_multipart_upload.return_value = 'upload-1'
        mocks.read_object_start.return_value = b'\x00\x00\x00\x18ftypisom'
        if copy_error:
            mocks.copy_object.side_effect = copy_error
        mocks.attach_mock(stack.enter_context(
            mock.patch('apps.media_assets.transcoding.create_job', return_value='job-new')), 'create_job')
        mocks.attach_mock(stack.enter_context(
            mock.patch('apps.media_assets.transcoding.get_job', return_value=job or complete_job())), 'get_job')
        return mocks

    def video_with_replacement(self, status='published', uploader=None):
        """A video with a ready (and, if published, public) file, plus a processing replacement."""
        video = make_video(self.author, status=status, source_type='upload')
        new = make_video_asset(uploader or self.admin, status=Status.PROCESSING,
                               processing_job_id='job-new', duration=None)
        video.pending_media_asset = new
        video.save()
        return video, video.media_asset, new

    def finish(self, asset):
        with self.captureOnCommitCallbacks(execute=True):
            refresh_video_processing(asset, force=True)
        asset.refresh_from_db()


class StartReplacementTests(ReplacementTestCase):

    def start(self, video, user):
        self.login(user)
        return self.client.post(reverse('media-video-upload-start'), {
            'video': str(video.pk), 'file_name': 'new.mp4', 'file_size': 5 * MB, 'mime_type': 'video/mp4',
        }, format='json')

    def test_admin_can_replace_published_and_archived(self):
        self.aws()
        for status in ('published', 'archived'):
            with self.subTest(status=status):
                video = make_video(self.author, status=status, source_type='upload')
                old = video.media_asset
                response = self.start(video, self.admin)
                self.assertEqual(response.status_code, 201, response.data)
                video.refresh_from_db()
                self.assertEqual(video.media_asset, old)   # still the live file
                self.assertEqual(str(video.pending_media_asset_id), response.data['asset']['id'])

    def test_contributor_cannot_replace_own_published_or_archived(self):
        aws = self.aws()
        for status in ('published', 'archived'):
            with self.subTest(status=status):
                video = make_video(self.author, status=status, source_type='upload')
                response = self.start(video, self.author)
                self.assertEqual(response.status_code, 400)
                self.assertIn('video', response.data)
        aws.create_multipart_upload.assert_not_called()

    def test_completed_replacement_stays_pending_while_processing(self):
        aws = self.aws()
        video = make_video(self.author, status='published', source_type='upload')
        old = video.media_asset
        asset_id = self.start(video, self.admin).data['asset']['id']

        response = self.client.post(reverse('media-video-upload-complete', args=[asset_id]),
                                    {'parts': [{'part_number': 1, 'etag': '"a"'}]}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        aws.create_job.assert_called_once()

        video.refresh_from_db()
        self.assertEqual((video.media_asset, str(video.pending_media_asset_id)), (old, asset_id))
        self.assertEqual(video.pending_media_asset.status, Status.PROCESSING)
        aws.copy_object.assert_not_called()

        aws.get_job.return_value = {'Status': 'PROGRESSING'}
        data = self.client.get(reverse('video-detail', args=[video.pk])).data
        self.assertEqual(data['media']['id'], str(old.pk))
        self.assertEqual(data['pending_media'], {
            'id': asset_id, 'status': 'processing', 'failure_reason': '', 'file_name': 'new.mp4',
        })

    def test_video_without_a_ready_file_takes_the_upload_at_once(self):
        self.aws()
        video = make_video(self.author, status='draft', source_type='upload', complete=False)
        processing = make_video_asset(self.author, status=Status.PROCESSING, duration=None)
        video.media_asset = processing
        video.save()

        asset_id = self.start(video, self.author).data['asset']['id']
        self.client.post(reverse('media-video-upload-complete', args=[asset_id]),
                         {'parts': [{'part_number': 1, 'etag': '"a"'}]}, format='json')
        video.refresh_from_db()
        self.assertEqual((str(video.media_asset_id), video.pending_media_asset), (asset_id, None))


class SwapTests(ReplacementTestCase):

    def test_published_swap_publishes_new_files_before_removing_old(self):
        aws = self.aws()
        video, old, new = self.video_with_replacement('published')
        old_public = [old.variants['public_mp4'], old.variants['public_poster']]

        with mock.patch('apps.public.signals.revalidate_public_site') as revalidate:
            self.finish(new)

        video.refresh_from_db()
        self.assertEqual((video.media_asset, video.pending_media_asset), (new, None))
        self.assertEqual(video.duration, Decimal('42.00'))
        self.assertEqual(new.variants['public_mp4'], f'public/{new.variants["mp4"]}')

        calls = [c[0] for c in aws.mock_calls if c[0] in ('copy_object', 'delete_objects', 'invalidate_cdn')]
        self.assertEqual(calls, ['copy_object', 'copy_object', 'delete_objects', 'invalidate_cdn'])
        aws.delete_objects.assert_called_once_with(old_public)
        aws.invalidate_cdn.assert_called_once_with([f'public/{transcoding.output_prefix(old)}*'])

        old.refresh_from_db()
        self.assertFalse(any(name.startswith('public_') for name in old.variants))
        revalidate.assert_called()   # save() on a published video refreshes the public site

    def test_public_api_serves_the_new_file_after_swap(self):
        self.aws()
        video, _, new = self.video_with_replacement('published')
        self.finish(new)
        player = self.client.get(reverse('public-video-detail', args=[video.slug])).data['video']['player']
        self.assertIn(str(new.pk), player['mp4_url'])

    def test_unpublished_swaps_do_not_touch_the_cdn(self):
        for status in ('draft', 'pending', 'archived'):
            with self.subTest(status=status):
                aws = self.aws()
                video, old, new = self.video_with_replacement(status)
                self.finish(new)
                video.refresh_from_db()
                self.assertEqual((video.media_asset, video.pending_media_asset), (new, None))
                aws.copy_object.assert_not_called()
                aws.delete_objects.assert_not_called()
                aws.invalidate_cdn.assert_not_called()

    def test_admin_replacement_is_logged_and_author_told(self):
        self.aws()
        video, _, new = self.video_with_replacement('published', uploader=self.admin)
        self.finish(new)
        activity = ContentActivity.for_content(video).get()
        self.assertEqual((activity.action, activity.actor, activity.changed_fields), ('edited', self.admin, ['media_asset']))
        notification = Notification.objects.get(recipient=self.author)
        self.assertEqual((notification.kind, notification.message), ('edited', 'Changed: video file.'))

    def test_authors_own_replacement_is_not_logged(self):
        self.aws()
        video, _, new = self.video_with_replacement('draft', uploader=self.author)
        self.finish(new)
        self.assertFalse(ContentActivity.for_content(video).exists())
        self.assertFalse(Notification.objects.exists())

    def test_superseded_replacement_is_not_swapped(self):
        self.aws()
        video, old, new = self.video_with_replacement('draft')
        newer = make_video_asset(self.admin, status=Status.UPLOADING, duration=None)
        video.pending_media_asset = newer
        video.save()
        self.finish(new)
        video.refresh_from_db()
        self.assertEqual((video.media_asset, video.pending_media_asset), (old, newer))

    def test_get_detail_finishes_and_shows_the_swap(self):
        self.aws()
        video, _, new = self.video_with_replacement('published')
        self.login(self.admin)
        with self.captureOnCommitCallbacks(execute=True):
            data = self.client.get(reverse('video-detail', args=[video.pk])).data
        self.assertEqual((data['media']['id'], data['pending_media']), (str(new.pk), None))
        self.assertEqual(Decimal(data['duration']), Decimal('42.00'))


class FailedReplacementTests(ReplacementTestCase):

    def test_failure_keeps_old_file_and_tells_the_uploader_only(self):
        self.aws(job={'Status': 'ERROR', 'ErrorMessage': 'bad input'})
        uploader = make_super_admin()
        video, old, new = self.video_with_replacement('published', uploader=uploader)

        with self.assertLogs('apps.media_assets.services', 'WARNING'):
            self.finish(new)

        video.refresh_from_db()
        self.assertEqual((video.media_asset, video.pending_media_asset), (old, new))
        self.assertEqual(new.status, Status.FAILED)

        notification = Notification.objects.get()
        self.assertEqual((notification.recipient, notification.kind), (uploader, 'video_failed'))
        self.assertTrue(notification.message.endswith('The current video is still in place.'))
        self.assertIn('new file', notification.title)
        self.assertEqual([m.to for m in mail.outbox], [[uploader.email]])

        self.login(self.admin)
        pending = self.client.get(reverse('video-detail', args=[video.pk])).data['pending_media']
        self.assertEqual(pending['status'], 'failed')
        self.assertTrue(pending['failure_reason'])

    def test_too_long_replacement_fails_the_same_way(self):
        self.aws(job=complete_job(seconds=75))
        video, old, new = self.video_with_replacement('published')
        self.finish(new)
        video.refresh_from_db()
        self.assertEqual((video.media_asset, new.status), (old, Status.FAILED))
        self.assertIn('60 seconds', new.failure_reason)

    def test_failed_first_upload_still_tells_the_contributor(self):
        self.aws(job={'Status': 'ERROR'})
        video = make_video(self.author, status='draft', source_type='upload', complete=False)
        asset = make_video_asset(self.author, status=Status.PROCESSING, processing_job_id='j', duration=None)
        video.media_asset = asset
        video.save()
        with self.assertLogs('apps.media_assets.services', 'WARNING'):
            self.finish(asset)
        notification = Notification.objects.get()
        self.assertEqual(notification.recipient, self.author)
        self.assertNotIn('still in place', notification.message)


class RetryAndCleanupTests(ReplacementTestCase):

    def test_swap_retried_by_process_videos_after_s3_error(self):
        aws = self.aws(copy_error=ClientError({'Error': {'Code': 'SlowDown'}}, 'CopyObject'))
        video, old, new = self.video_with_replacement('published')

        with self.assertLogs('apps.media_assets.services', 'ERROR'):
            self.finish(new)
        video.refresh_from_db()
        self.assertEqual(new.status, Status.READY)
        self.assertEqual((video.media_asset, video.pending_media_asset), (old, new))   # nothing half-done
        aws.delete_objects.assert_not_called()

        aws.copy_object.side_effect = None
        with self.captureOnCommitCallbacks(execute=True):
            call_command('process_videos', stdout=mock.Mock())
        video.refresh_from_db()
        self.assertEqual((video.media_asset, video.pending_media_asset), (new, None))
        aws.delete_objects.assert_called_once()

    def test_cleanup_keeps_a_waiting_replacement(self):
        self.aws()
        video, _, new = self.video_with_replacement('draft')
        Media_asset.objects.filter(pk=new.pk).update(
            status=Status.READY, created_at=timezone.now() - timedelta(days=60))
        with mock.patch('apps.media_assets.storage.list_keys', return_value=[]):
            call_command('cleanup_media', '--include-unused', stdout=mock.Mock())
        self.assertTrue(Media_asset.objects.filter(pk=new.pk).exists())


class SubmissionWhileReplacingTests(ReplacementTestCase):

    def test_submit_and_publish_wait_for_a_replacement_in_progress(self):
        for status in (Status.UPLOADING, Status.PROCESSING):
            with self.subTest(status=status):
                video, _, new = self.video_with_replacement('draft', uploader=self.author)
                Media_asset.objects.filter(pk=new.pk).update(status=status)
                self.login(self.author)
                response = self.client.post(reverse('video-submit', args=[video.pk]))
                self.assertEqual(response.status_code, 400)
                self.assertIn('media_asset', response.data)

        pending, _, new = self.video_with_replacement('pending')
        self.login(self.admin)
        self.assertEqual(self.client.post(reverse('video-publish', args=[pending.pk])).status_code, 400)

    def test_failed_replacement_does_not_block(self):
        self.aws()   # the response includes a signed preview link
        video, _, new = self.video_with_replacement('draft', uploader=self.author)
        Media_asset.objects.filter(pk=new.pk).update(status=Status.FAILED)
        self.login(self.author)
        self.assertEqual(self.client.post(reverse('video-submit', args=[video.pk])).status_code, 200)


class DiscardFailedReplacementTests(ReplacementTestCase):

    def discard(self, video, user):
        self.login(user)
        return self.client.post(reverse('video-discard-pending-media', args=[video.pk]))

    def failed_replacement(self, status='published', uploader=None):
        video, old, new = self.video_with_replacement(status, uploader=uploader)
        Media_asset.objects.filter(pk=new.pk).update(status=Status.FAILED, failure_reason='Too long.')
        return video, old, new

    def test_admin_discards_a_failed_replacement(self):
        aws = self.aws()
        video, old, new = self.failed_replacement('published')

        response = self.discard(video, self.admin)

        self.assertEqual(response.status_code, 200, response.data)
        self.assertIsNone(response.data['pending_media'])
        self.assertEqual(response.data['media']['id'], str(old.pk))
        video.refresh_from_db()
        self.assertEqual((video.media_asset, video.pending_media_asset), (old, None))
        self.assertTrue(Media_asset.objects.filter(pk=new.pk).exists())   # cleanup_media removes it later
        aws.delete_objects.assert_not_called()

    def test_author_discards_on_their_own_draft(self):
        self.aws()
        video, _, _ = self.failed_replacement('draft', uploader=self.author)
        self.assertEqual(self.discard(video, self.author).status_code, 200)

    def test_only_a_failed_file_can_be_discarded(self):
        self.aws()
        for status in (Status.UPLOADING, Status.PROCESSING, Status.READY):
            with self.subTest(status=status):
                video, _, new = self.video_with_replacement('published')
                Media_asset.objects.filter(pk=new.pk).update(status=status)
                response = self.discard(video, self.admin)
                self.assertEqual(response.status_code, 400)
                video.refresh_from_db()
                self.assertEqual(video.pending_media_asset, new)

        plain = make_video(self.author, status='published', source_type='upload')
        self.assertEqual(self.discard(plain, self.admin).status_code, 400)

    def test_contributor_cannot_discard_on_a_published_video(self):
        self.aws()
        video, _, new = self.failed_replacement('published', uploader=self.admin)
        self.assertEqual(self.discard(video, self.author).status_code, 403)
        video.refresh_from_db()
        self.assertEqual(video.pending_media_asset, new)

    def test_the_uploader_can_discard_their_own_failed_file(self):
        # a contributor's replacement failed after they submitted the draft
        self.aws()
        video, _, _ = self.failed_replacement('pending', uploader=self.author)
        self.assertEqual(self.discard(video, self.author).status_code, 200)

    def test_someone_elses_video_is_not_found(self):
        self.aws()
        video, _, _ = self.failed_replacement('draft')
        self.assertEqual(self.discard(video, make_user()).status_code, 404)
