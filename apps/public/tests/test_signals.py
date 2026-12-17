"""Saving content tells the public site to refresh; failures never reach the caller."""

import json
import urllib.error
from unittest import mock

from django.test import override_settings

from apps.blogs.models import Blog
from django.urls import reverse

from apps.core.tests.helpers import (
    UnboxAPITestCase, UnboxTestCase, make_admin, make_blog, make_category, make_image, make_user, make_video,
)
from apps.moderation.services import perform_transition
from apps.public import revalidate

VIDEO_TAGS = ['videos', 'home', 'categories', 'sitemap']
BLOG_TAGS = ['blogs', 'home', 'categories', 'sitemap']
CATEGORY_TAGS = ['categories', 'videos', 'blogs', 'home', 'sitemap']


class SignalTests(UnboxTestCase):

    def setUp(self):
        super().setUp()
        self.author = make_user()
        self.admin = make_admin()
        self.category = make_category()
        patcher = mock.patch('apps.public.signals.revalidate_public_site')
        self.revalidate = patcher.start()
        self.addCleanup(patcher.stop)

    def calls(self):
        return [sorted(c.args[0]) for c in self.revalidate.call_args_list]

    def test_saving_published_content(self):
        video = make_video(self.author, status='published', category=self.category)
        self.revalidate.assert_called_once_with(VIDEO_TAGS)
        self.revalidate.reset_mock()

        make_blog(self.author, status='published', category=self.category)
        self.revalidate.assert_called_once_with(BLOG_TAGS)
        self.revalidate.reset_mock()

        video.title = 'Edited while published'
        video.save()
        self.revalidate.assert_called_once_with(VIDEO_TAGS)

    def test_saving_unpublished_content_does_nothing(self):
        for status in ('draft', 'pending', 'changes_requested', 'rejected', 'archived'):
            with self.subTest(status=status):
                blog = make_blog(self.author, status=status, category=self.category)
                blog.title = 'Edited'
                blog.save()
                video = make_video(self.author, status=status, category=self.category)
                video.save()
        self.revalidate.assert_not_called()

    def test_transitions_into_and_out_of_published(self):
        blog = make_blog(self.author, status='pending', category=self.category)
        perform_transition(blog, self.admin, 'publish')
        self.assertEqual(self.calls(), [sorted(BLOG_TAGS)])

        perform_transition(blog, self.admin, 'archive')   # leaving published also refreshes
        self.assertEqual(len(self.calls()), 2)

        self.revalidate.reset_mock()
        draft = make_blog(self.author, status='draft', category=self.category)
        perform_transition(draft, self.author, 'submit')
        self.revalidate.assert_not_called()

    def test_reloaded_published_item_edited_to_draft(self):
        blog = make_blog(self.author, status='published', category=self.category)
        self.revalidate.reset_mock()
        loaded = Blog.objects.get(pk=blog.pk)
        loaded.status = 'draft'
        loaded.save()
        self.revalidate.assert_called_once_with(BLOG_TAGS)

    def test_deleting_published_content(self):
        blog = make_blog(self.author, status='published', category=self.category)
        draft = make_blog(self.author, status='draft', category=self.category)
        self.revalidate.reset_mock()
        draft.delete()
        self.revalidate.assert_not_called()
        blog.delete()
        self.revalidate.assert_called_once_with(BLOG_TAGS)

    def test_category_save_and_delete(self):
        self.revalidate.reset_mock()
        self.category.name = 'Renamed'
        self.category.save()
        self.revalidate.assert_called_once_with(CATEGORY_TAGS)

        self.revalidate.reset_mock()
        make_category().delete()
        self.assertEqual(self.revalidate.call_count, 2)  # created, then deleted
        self.assertTrue(all(c.args[0] == CATEGORY_TAGS for c in self.revalidate.call_args_list))


@override_settings(
    PUBLIC_SITE_REVALIDATE_URL='https://site.unbox.test/api/revalidate',
    PUBLIC_SITE_REVALIDATE_SECRET='shh',
    PUBLIC_SITE_REVALIDATE_DELAY=0,
)
class RevalidateTests(UnboxTestCase):

    def test_sends_after_commit_in_a_background_thread(self):
        with mock.patch('apps.public.revalidate.threading.Thread') as thread:
            with self.captureOnCommitCallbacks(execute=False) as callbacks:
                revalidate.revalidate_public_site(['home', 'blogs', 'home'])
            thread.assert_not_called()  # nothing before commit
            for callback in callbacks:
                callback()
        thread.assert_called_once()
        kwargs = thread.call_args.kwargs
        self.assertEqual(kwargs['target'], revalidate._send)
        self.assertEqual(kwargs['args'], ('https://site.unbox.test/api/revalidate', 'shh', ['blogs', 'home'], 0))
        self.assertTrue(kwargs['daemon'])
        thread.return_value.start.assert_called_once()

    @override_settings(PUBLIC_SITE_REVALIDATE_URL='')
    def test_not_configured_does_nothing(self):
        with mock.patch('apps.public.revalidate.threading.Thread') as thread:
            with self.captureOnCommitCallbacks(execute=True) as callbacks:
                revalidate.revalidate_public_site(['home'])
        self.assertEqual(callbacks, [])
        thread.assert_not_called()

    def test_request_shape(self):
        with mock.patch('apps.public.revalidate.urllib.request.urlopen') as urlopen:
            revalidate._send('https://site.unbox.test/api/revalidate', 'shh', ['home'], 0)
        request = urlopen.call_args.args[0]
        self.assertEqual((request.full_url, request.get_method()), ('https://site.unbox.test/api/revalidate', 'POST'))
        self.assertEqual(request.get_header('X-revalidate-secret'), 'shh')
        self.assertEqual(json.loads(request.data), {'tags': ['home']})
        self.assertEqual(urlopen.call_args.kwargs['timeout'], 5)

    def test_failing_http_call_never_raises(self):
        for error in (urllib.error.URLError('down'), TimeoutError(), ValueError('bad url'),
                      urllib.error.HTTPError('u', 500, 'boom', {}, None)):
            with self.subTest(error=type(error).__name__):
                with mock.patch('apps.public.revalidate.urllib.request.urlopen', side_effect=error), \
                        self.assertLogs('apps.public.revalidate', 'WARNING'):
                    revalidate._send('https://site.unbox.test/api/revalidate', 'shh', ['home'], 0)

    def test_publishing_succeeds_when_the_site_is_down(self):
        class InlineThread:
            def __init__(self, target, args, daemon):
                self.target, self.args = target, args

            def start(self):
                self.target(*self.args)

        author, admin = make_user(), make_admin()
        blog = make_blog(author, status='pending')
        with mock.patch('apps.public.revalidate.threading.Thread', InlineThread), \
                mock.patch('apps.public.revalidate.urllib.request.urlopen', side_effect=OSError('down')) as urlopen, \
                self.assertLogs('apps.public.revalidate', 'WARNING'):
            with self.captureOnCommitCallbacks(execute=True):
                perform_transition(blog, admin, 'publish')
        urlopen.assert_called()
        blog.refresh_from_db()
        self.assertEqual(blog.status, 'published')


class SharedDetailsTests(UnboxAPITestCase):
    """Names and alt text live outside the content but show with it."""

    def setUp(self):
        super().setUp()
        self.author = make_user(name='Aroha')
        self.admin = make_admin()
        patcher = mock.patch('apps.public.signals.revalidate_public_site')
        self.revalidate = patcher.start()
        self.addCleanup(patcher.stop)

    def tags(self):
        return sorted({tag for c in self.revalidate.call_args_list for tag in c.args[0]})

    def rename(self, name):
        self.login(self.author)
        self.revalidate.reset_mock()
        response = self.client.patch(reverse('current_user'), {'name': name}, format='json')
        self.assertEqual(response.status_code, 200, response.data)

    def test_renaming_refreshes_where_the_name_is_shown(self):
        make_video(self.author, status='published')
        make_blog(self.author, status='published')
        self.rename('Aroha Ngata')
        self.assertEqual(self.tags(), sorted(set(VIDEO_TAGS + BLOG_TAGS)))

    def test_only_the_kinds_they_have_published(self):
        make_blog(self.author, status='published')
        make_video(self.author, status='draft')
        self.rename('Aroha Ngata')
        self.assertEqual(self.tags(), sorted(BLOG_TAGS))

    def test_nothing_published_or_nothing_changed(self):
        make_video(self.author, status='pending')
        self.rename('Aroha Ngata')
        self.revalidate.assert_not_called()

        make_video(self.author, status='published')
        self.rename('Aroha Ngata')   # same name
        self.revalidate.assert_not_called()

        self.login(self.author)
        self.revalidate.reset_mock()
        self.client.patch(reverse('current_user'), {'email_notifications': False}, format='json')
        self.revalidate.assert_not_called()

    def edit_alt_text(self, image, alt_text):
        self.login(self.admin)
        self.revalidate.reset_mock()
        response = self.client.patch(reverse('media-detail', args=[image.pk]), {'alt_text': alt_text}, format='json')
        self.assertEqual(response.status_code, 200, response.data)

    def test_alt_text_refreshes_published_items_using_the_image(self):
        image = make_image(self.author)
        make_video(self.author, status='published', thumbnail=image)
        self.edit_alt_text(image, 'Sunrise over Lake Tekapo')
        self.assertEqual(self.tags(), sorted(VIDEO_TAGS))

        cover = make_image(self.author)
        make_blog(self.author, status='published', cover_image=cover)
        self.edit_alt_text(cover, 'Whales off Kaikoura')
        self.assertEqual(self.tags(), sorted(BLOG_TAGS))

    def test_alt_text_on_unpublished_or_unused_images_refreshes_nothing(self):
        unused = make_image(self.author)
        self.edit_alt_text(unused, 'Nothing uses this')
        self.revalidate.assert_not_called()

        draft_image = make_image(self.author)
        make_video(self.author, status='draft', thumbnail=draft_image)
        self.edit_alt_text(draft_image, 'Only a draft uses this')
        self.revalidate.assert_not_called()

        image = make_image(self.author)
        make_video(self.author, status='published', thumbnail=image)
        self.edit_alt_text(image, 'Same text')
        self.edit_alt_text(image, 'Same text')   # unchanged the second time
        self.revalidate.assert_not_called()
