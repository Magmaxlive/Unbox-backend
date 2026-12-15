from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase, override_settings

from apps.videos import embeds


def fake_response(status, body=None):
    response = MagicMock()
    response.status_code = status
    response.json.return_value = body if body is not None else {}
    return response


@override_settings(VIDEO_EMBED_CHECK=True, INSTAGRAM_OEMBED_ACCESS_TOKEN='')
class InstagramVerifyTests(SimpleTestCase):
    def setUp(self):
        self.parsed = embeds.parse_embed_url('https://www.instagram.com/reel/ABC123/')

    @patch('apps.videos.embeds.requests.get')
    def test_tokenless_request_sends_only_the_url(self, get):
        get.return_value = fake_response(200)
        embeds.verify_embed(self.parsed)
        kwargs = get.call_args.kwargs
        self.assertEqual(kwargs['params'], {'url': 'https://www.instagram.com/p/ABC123/'})
        self.assertNotIn('Authorization', kwargs['headers'])

    @override_settings(INSTAGRAM_OEMBED_ACCESS_TOKEN='app|secret')
    @patch('apps.videos.embeds.requests.get')
    def test_configured_token_is_sent_as_bearer_header(self, get):
        get.return_value = fake_response(200)
        embeds.verify_embed(self.parsed)
        self.assertEqual(get.call_args.kwargs['headers']['Authorization'], 'Bearer app|secret')

    @patch('apps.videos.embeds.requests.get')
    def test_missing_post_says_video_not_found(self, get):
        get.return_value = fake_response(404)
        with self.assertRaisesMessage(embeds.EmbedError, "couldn't find this video"):
            embeds.verify_embed(self.parsed)

    @patch('apps.videos.embeds.requests.get')
    def test_media_not_found_error_says_video_not_found(self, get):
        # What Meta really returns for a missing post (code 24, subcode 2207045)
        get.return_value = fake_response(
            400, {'error': {'code': 24, 'error_subcode': 2207045}}
        )
        with self.assertRaisesMessage(embeds.EmbedError, "couldn't find this video"):
            embeds.verify_embed(self.parsed)

    @patch('apps.videos.embeds.requests.get')
    def test_token_rejection_is_logged_and_not_blamed_on_the_link(self, get):
        get.return_value = fake_response(400, {'error': {'code': 190}})
        with self.assertLogs('apps.videos.embeds', level='ERROR'):
            with self.assertRaisesMessage(embeds.EmbedError, 'right now'):
                embeds.verify_embed(self.parsed)

    @patch('apps.videos.embeds.requests.get')
    def test_youtube_still_sends_format_json(self, get):
        get.return_value = fake_response(200)
        parsed = embeds.parse_embed_url('https://youtu.be/dQw4w9WgXcQ')
        embeds.verify_embed(parsed)
        self.assertEqual(get.call_args.kwargs['params']['format'], 'json')