"""Upload validation: image and video types/sizes, the MP4/MOV header check, attachable images."""

from unittest import mock

from django.urls import reverse
from rest_framework import serializers

from apps.core.tests.helpers import UnboxAPITestCase, UnboxTestCase, make_admin, make_image, make_user, make_video, make_video_asset
from apps.media_assets.models import Media_asset
from apps.media_assets.serializers import ImageUploadRequestSerializer
from apps.media_assets.services import _looks_like_mp4_or_mov
from apps.media_assets.validators import validate_image_asset

MB = 1024 * 1024
Status = Media_asset.Status


class ImageUploadRequestTests(UnboxAPITestCase):

    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.login(self.user)

    def validate(self, **data):
        payload = {'file_name': 'photo.jpg', 'mime_type': 'image/jpeg', 'file_size': 1000}
        payload.update(data)
        serializer = ImageUploadRequestSerializer(data=payload)
        return serializer.is_valid(), serializer.errors

    def test_allowed_types(self):
        for mime in ('image/jpeg', 'image/png', 'image/webp'):
            with self.subTest(mime=mime):
                self.assertTrue(self.validate(mime_type=mime)[0])
        for mime in ('image/gif', 'image/svg+xml', 'application/pdf', 'video/mp4', ''):
            with self.subTest(mime=mime):
                valid, errors = self.validate(mime_type=mime)
                self.assertFalse(valid)
                self.assertIn('mime_type', errors)

    def test_10_mb_limit(self):
        self.assertTrue(self.validate(file_size=10 * MB)[0])
        valid, errors = self.validate(file_size=10 * MB + 1)
        self.assertFalse(valid)
        self.assertIn('file_size', errors)
        self.assertFalse(self.validate(file_size=0)[0])

    def test_upload_request_endpoint_with_storage_mocked(self):
        presigned = {'url': 'https://upload.example.test', 'fields': {'key': 'k'}}
        with mock.patch('apps.media_assets.storage.create_presigned_upload', return_value=presigned) as create:
            response = self.client.post(reverse('media-upload-request'),
                                        {'file_name': '../../evil/photo.png', 'mime_type': 'image/png', 'file_size': 2048},
                                        format='json')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data['upload'], presigned)
        asset = Media_asset.objects.get()
        self.assertEqual((asset.status, asset.file_name, asset.uploaded_by), (Status.UPLOADING, 'photo.png', self.user))
        self.assertRegex(asset.storage_key, r'^originals/\d{4}/\d{2}/[0-9a-f-]{36}\.png$')
        self.assertEqual(create.call_args.kwargs['max_bytes'], 2048)

    def test_upload_request_refuses_big_files_before_touching_storage(self):
        with mock.patch('apps.media_assets.storage.create_presigned_upload') as create:
            response = self.client.post(reverse('media-upload-request'),
                                        {'file_name': 'a.jpg', 'mime_type': 'image/jpeg', 'file_size': 10 * MB + 1},
                                        format='json')
        self.assertEqual(response.status_code, 400)
        create.assert_not_called()
        self.assertFalse(Media_asset.objects.exists())


class VideoUploadStartTests(UnboxAPITestCase):

    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.video = make_video(self.user, source_type='upload', complete=False)
        self.login(self.user)

    def start(self, **data):
        payload = {'video': str(self.video.pk), 'file_name': 'clip.mp4', 'file_size': 20 * MB, 'mime_type': 'video/mp4'}
        payload.update(data)
        with mock.patch('apps.media_assets.storage.create_multipart_upload', return_value='upload-1') as create:
            response = self.client.post(reverse('media-video-upload-start'), payload, format='json')
        return response, create

    def test_mp4_and_mov_accepted(self):
        for mime in ('video/mp4', 'video/quicktime'):
            with self.subTest(mime=mime):
                response, create = self.start(mime_type=mime)
                self.assertEqual(response.status_code, 201, response.data)
                create.assert_called_once()
        self.video.refresh_from_db()
        self.assertIsNotNone(self.video.pending_media_asset)

    def test_other_types_and_oversize_refused(self):
        cases = {
            'mime_type': dict(mime_type='video/x-msvideo'),
            'file_size': dict(file_size=500 * MB + 1),
        }
        for field, extra in cases.items():
            with self.subTest(field=field):
                response, create = self.start(**extra)
                self.assertEqual(response.status_code, 400)
                self.assertIn(field, response.data)
                create.assert_not_called()

    def test_only_own_editable_upload_videos(self):
        cases = {
            'embed video': make_video(self.user, source_type='embed'),
            "someone else's": make_video(make_user(), source_type='upload'),
            'published': make_video(self.user, source_type='upload', status='published'),
            'pending': make_video(self.user, source_type='upload', status='pending'),
        }
        for label, video in cases.items():
            with self.subTest(case=label):
                response, create = self.start(video=str(video.pk))
                self.assertEqual(response.status_code, 400)
                self.assertIn('video', response.data)
                create.assert_not_called()


class Mp4HeaderTests(UnboxTestCase):

    def test_header_check(self):
        good = [
            b'\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00',
            b'\x00\x00\x00\x14ftypqt  \x00\x00\x00\x00',
            b'\x00\x00\x00\x08wide\x00\x00\x00\x00mdat',
            b'\x00\x00\x00\x08moov',
        ]
        bad = [
            b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR',
            b'\xff\xd8\xff\xe0\x00\x10JFIF\x00',
            b'%PDF-1.7\n%\xe2\xe3\xcf\xd3',
            b'RIFF\x00\x00\x00\x00AVI LIST',
            b'\x00\x00\x00',
            b'',
        ]
        for header in good:
            with self.subTest(header=header):
                self.assertTrue(_looks_like_mp4_or_mov(header))
        for header in bad:
            with self.subTest(header=header):
                self.assertFalse(_looks_like_mp4_or_mov(header))


class CompleteVideoUploadTests(UnboxAPITestCase):
    """Finishing a multipart upload, with S3 and MediaConvert mocked."""

    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.video = make_video(self.user, source_type='upload', complete=False)
        self.asset = make_video_asset(self.user, status=Status.UPLOADING, file_size=5 * MB,
                                      multipart_upload_id='upload-1', duration=None)
        self.video.pending_media_asset = self.asset
        self.video.save()
        self.login(self.user)

    def complete(self, header):
        storage = mock.patch.multiple(
            'apps.media_assets.storage',
            complete_multipart_upload=mock.DEFAULT,
            get_object_size=mock.DEFAULT,
            read_object_start=mock.DEFAULT,
            delete_objects=mock.DEFAULT,
            abort_multipart_upload=mock.DEFAULT,
        )
        with storage as fake, mock.patch('apps.media_assets.transcoding.create_job', return_value='job-1') as job:
            fake['get_object_size'].return_value = 5 * MB
            fake['read_object_start'].return_value = header
            response = self.client.post(reverse('media-video-upload-complete', args=[self.asset.pk]),
                                        {'parts': [{'part_number': 1, 'etag': '"abc"'}]}, format='json')
        return response, fake, job

    def test_real_mp4_is_attached_and_processed(self):
        response, fake, job = self.complete(b'\x00\x00\x00\x18ftypisom')
        self.assertEqual(response.status_code, 200, response.data)
        job.assert_called_once()
        self.asset.refresh_from_db()
        self.video.refresh_from_db()
        self.assertEqual((self.asset.status, self.asset.processing_job_id), (Status.PROCESSING, 'job-1'))
        self.assertEqual((self.video.media_asset, self.video.pending_media_asset), (self.asset, None))

    def test_renamed_image_is_refused_before_processing(self):
        response, fake, job = self.complete(b'\x89PNG\r\n\x1a\n\x00\x00\x00\r')
        self.assertEqual(response.status_code, 400)
        job.assert_not_called()
        fake['delete_objects'].assert_called_once_with([self.asset.storage_key])
        self.asset.refresh_from_db()
        self.video.refresh_from_db()
        self.assertEqual(self.asset.status, Status.FAILED)
        self.assertIsNone(self.video.media_asset)
        self.assertIsNone(self.video.pending_media_asset)


class AttachableImageTests(UnboxTestCase):

    def setUp(self):
        super().setUp()
        self.owner = make_user()
        self.request = mock.Mock(user=self.owner)

    def test_rules(self):
        self.assertIsNone(validate_image_asset(None, self.request))
        ready = make_image(self.owner)
        self.assertEqual(validate_image_asset(ready, self.request), ready)

        refused = {
            'not an image': make_video_asset(self.owner),
            'still processing': make_image(self.owner, status=Status.PROCESSING),
            'failed': make_image(self.owner, status=Status.FAILED),
            "someone else's": make_image(make_user()),
        }
        for label, asset in refused.items():
            with self.subTest(case=label):
                with self.assertRaises(serializers.ValidationError):
                    validate_image_asset(asset, self.request)

    def test_admins_may_use_anyones_image(self):
        image = make_image(make_user())
        self.assertEqual(validate_image_asset(image, mock.Mock(user=make_admin())), image)
