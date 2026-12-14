"""Video completeness checks and embed links (oEmbed is always mocked)."""

from decimal import Decimal
from unittest import mock

import requests
from django.test import override_settings
from django.urls import reverse

from apps.core.tests.helpers import UnboxAPITestCase, UnboxTestCase, make_user, make_video, make_video_asset
from apps.media_assets.models import Media_asset
from apps.videos.embeds import EmbedError, build_player_url, parse_embed_url, verify_embed
from apps.videos.models import Video

Status = Media_asset.Status


class SubmissionErrorTests(UnboxTestCase):

    def setUp(self):
        super().setUp()
        self.user = make_user()

    def errors(self, video):
        return video.get_submission_errors()

    def test_complete_videos_have_no_errors(self):
        self.assertEqual(self.errors(make_video(self.user, source_type='embed')), {})
        self.assertEqual(self.errors(make_video(self.user, source_type='upload')), {})

    def test_shared_requirements(self):
        for field in ('category', 'thumbnail'):
            with self.subTest(field=field):
                video = make_video(self.user, **{field: None})
                self.assertEqual(set(self.errors(video)), {field})
        for blank in ('', '   \n'):
            with self.subTest(description=blank):
                video = make_video(self.user, description=blank)
                self.assertEqual(set(self.errors(video)), {'description'})

    def test_upload_needs_a_ready_file_of_at_most_60_seconds(self):
        def video_with(asset, duration=None):
            return make_video(self.user, source_type='upload', media_asset=asset, duration=duration)

        self.assertEqual(set(self.errors(video_with(None))), {'media_asset'})
        for status in (Status.UPLOADING, Status.PROCESSING, Status.FAILED):
            with self.subTest(status=status):
                asset = make_video_asset(self.user, status=status)
                self.assertEqual(set(self.errors(video_with(asset))), {'media_asset'})

        ready = make_video_asset(self.user)
        self.assertEqual(self.errors(video_with(ready, Decimal('60.00'))), {})
        self.assertEqual(set(self.errors(video_with(ready, Decimal('60.01')))), {'media_asset'})

    def test_embed_needs_provider_and_id(self):
        for missing in ({'provider': ''}, {'external_id': ''}):
            with self.subTest(missing=missing):
                video = make_video(self.user, source_type='embed', **missing)
                self.assertEqual(set(self.errors(video)), {'source_url'})


class ParseEmbedUrlTests(UnboxTestCase):

    def test_supported_links(self):
        cases = {
            'https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=10': ('youtube', 'dQw4w9WgXcQ'),
            'youtu.be/dQw4w9WgXcQ': ('youtube', 'dQw4w9WgXcQ'),
            'https://m.youtube.com/shorts/dQw4w9WgXcQ': ('youtube', 'dQw4w9WgXcQ'),
            'https://vimeo.com/76979871': ('vimeo', '76979871'),
            'https://vimeo.com/76979871/abc123': ('vimeo', '76979871:abc123'),
            'https://player.vimeo.com/video/76979871?h=abc123': ('vimeo', '76979871:abc123'),
            'https://www.tiktok.com/@kiwi.user/video/7234567890123456789': ('tiktok', '7234567890123456789'),
            'https://www.instagram.com/reel/C1a2B3c4D5e/': ('instagram', 'C1a2B3c4D5e'),
        }
        for url, expected in cases.items():
            with self.subTest(url=url):
                parsed = parse_embed_url(url)
                self.assertEqual((parsed.provider, parsed.external_id), expected)

    def test_refused_links(self):
        for url in (
            '', 'not a url', 'ftp://youtube.com/watch?v=dQw4w9WgXcQ',
            'https://youtube.com/watch?v=short', 'https://vimeo.com/channels/staffpicks',
            'https://vm.tiktok.com/ZMabc/', 'https://www.instagram.com/someone/',
            'https://evil.example/watch?v=dQw4w9WgXcQ', 'https://youtube.com.evil.example/watch?v=dQw4w9WgXcQ',
        ):
            with self.subTest(url=url):
                with self.assertRaises(EmbedError):
                    parse_embed_url(url)

    def test_player_urls(self):
        self.assertEqual(build_player_url('youtube', 'dQw4w9WgXcQ'), 'https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ')
        self.assertEqual(build_player_url('vimeo', '1:ab'), 'https://player.vimeo.com/video/1?h=ab')
        self.assertEqual(build_player_url('youtube', ''), '')


@override_settings(VIDEO_EMBED_CHECK=True)
class VerifyEmbedTests(UnboxTestCase):

    def setUp(self):
        super().setUp()
        self.parsed = parse_embed_url('https://youtu.be/dQw4w9WgXcQ')

    def check(self, status_code=None, error=None):
        response = mock.Mock(status_code=status_code)
        with mock.patch('apps.videos.embeds.requests.get', return_value=response, side_effect=error) as get:
            verify_embed(self.parsed)
        return get

    def test_existing_video_passes(self):
        get = self.check(200)
        get.assert_called_once()
        self.assertEqual(get.call_args.args[0], 'https://www.youtube.com/oembed')
        self.assertEqual(get.call_args.kwargs['params']['url'], 'https://www.youtube.com/watch?v=dQw4w9WgXcQ')
        self.assertIn('timeout', get.call_args.kwargs)

    def test_failures_become_embed_errors(self):
        for code in (400, 401, 403, 404, 429, 500, 503):
            with self.subTest(code=code):
                with self.assertRaises(EmbedError):
                    self.check(code)
        with self.assertRaises(EmbedError):
            self.check(error=requests.Timeout())

    @override_settings(VIDEO_EMBED_CHECK=False)
    def test_check_can_be_turned_off(self):
        with mock.patch('apps.videos.embeds.requests.get') as get:
            verify_embed(self.parsed)
        get.assert_not_called()


@override_settings(VIDEO_EMBED_CHECK=True)
class EmbedApiTests(UnboxAPITestCase):

    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.login(self.user)

    def create(self, url, oembed_status=200):
        with mock.patch('apps.videos.embeds.requests.get', return_value=mock.Mock(status_code=oembed_status)) as get:
            response = self.client.post(reverse('video-list'),
                                        {'title': 'Surf', 'source_type': 'embed', 'source_url': url}, format='json')
        return response, get

    def test_valid_link_is_stored_canonically(self):
        response, get = self.create('youtu.be/dQw4w9WgXcQ')
        self.assertEqual(response.status_code, 201, response.data)
        video = Video.objects.get()
        self.assertEqual((video.provider, video.external_id, video.source_url),
                         ('youtube', 'dQw4w9WgXcQ', 'https://www.youtube.com/watch?v=dQw4w9WgXcQ'))
        self.assertEqual(response.data['player_url'], 'https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ')

    def test_missing_video_refused(self):
        response, _ = self.create('https://youtu.be/dQw4w9WgXcQ', oembed_status=404)
        self.assertEqual(response.status_code, 400)
        self.assertIn('source_url', response.data)
        self.assertFalse(Video.objects.exists())

    def test_unsupported_host_refused_without_lookup(self):
        response, get = self.create('https://evil.example/video/1')
        self.assertEqual(response.status_code, 400)
        get.assert_not_called()

    def test_client_cannot_set_provider_or_id(self):
        with mock.patch('apps.videos.embeds.requests.get', return_value=mock.Mock(status_code=200)):
            self.client.post(reverse('video-list'), {
                'title': 'Surf', 'source_type': 'embed', 'source_url': 'https://youtu.be/dQw4w9WgXcQ',
                'provider': 'vimeo', 'external_id': 'javascript:alert(1)', 'status': 'published',
            }, format='json')
        video = Video.objects.get()
        self.assertEqual((video.provider, video.external_id, video.status), ('youtube', 'dQw4w9WgXcQ', 'draft'))

    def test_upload_video_cannot_have_a_link(self):
        response = self.client.post(reverse('video-list'), {
            'title': 'Clip', 'source_type': 'upload', 'source_url': 'https://youtu.be/dQw4w9WgXcQ'}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_type_cannot_change(self):
        video = make_video(self.user, source_type='embed')
        response = self.client.patch(reverse('video-detail', args=[video.pk]), {'source_type': 'upload'}, format='json')
        self.assertEqual(response.status_code, 400)
