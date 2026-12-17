"""The public site's read-only API: only published content, nothing internal."""

import json
from datetime import timedelta

from django.conf import settings
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.tests.helpers import (
    CDN, EMAIL_RE, INTERNAL_KEYS, STATUSES, UnboxAPITestCase, all_keys, csrf_client, login,
    make_admin, make_blog, make_category, make_super_admin, make_user, make_video, throttle_rates,
)

SECRET_NOTE = 'INTERNAL-REVIEW-NOTE-XYZ'


def slug_list(items):
    return [item['slug'] for item in items]


class PublicContentFixture(UnboxAPITestCase):
    """One video and one blog in every status, all in the same active category."""

    def setUp(self):
        super().setUp()
        self.author = make_user(name='Aroha Writer', email='aroha.private@example.test')
        self.reviewer = make_admin(email='reviewer.private@example.test')
        self.category = make_category(name='Coast', created_by=self.reviewer)

        self.videos, self.blogs = {}, {}
        for status in STATUSES:
            extra = dict(reviewed_by=self.reviewer, reviewed_at=timezone.now(), rejection_reason=SECRET_NOTE)
            self.videos[status] = make_video(
                self.author, status=status, category=self.category, title=f'Video {status}', **extra)
            self.blogs[status] = make_blog(
                self.author, status=status, category=self.category, title=f'Blog {status}', **extra)

        self.all_list_urls = [
            reverse('public-home'),
            reverse('public-video-list'),
            reverse('public-blog-list'),
            reverse('public-category-list'),
            reverse('public-category-detail', args=[self.category.slug]),
            reverse('public-sitemap'),
            reverse('public-video-detail', args=['video-published']),
            reverse('public-blog-detail', args=['blog-published']),
        ]


class OnlyPublishedContentTests(PublicContentFixture):

    def test_home_lists_only_published(self):
        data = self.client.get(reverse('public-home')).data
        self.assertEqual(slug_list(data['latest_videos']), ['video-published'])
        self.assertEqual(slug_list(data['latest_blogs']), ['blog-published'])
        [category] = data['categories']
        self.assertEqual((category['slug'], category['video_count'], category['blog_count']),
                         (self.category.slug, 1, 1))

    def test_video_list_only_published(self):
        response = self.client.get(reverse('public-video-list'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['count'], 1)
        self.assertEqual(slug_list(response.data['results']), ['video-published'])

    def test_blog_list_only_published(self):
        response = self.client.get(reverse('public-blog-list'))
        self.assertEqual(response.data['count'], 1)
        self.assertEqual(slug_list(response.data['results']), ['blog-published'])

    def test_sitemap_only_published(self):
        data = self.client.get(reverse('public-sitemap')).data
        self.assertEqual(slug_list(data['videos']), ['video-published'])
        self.assertEqual(slug_list(data['blogs']), ['blog-published'])
        self.assertEqual(slug_list(data['categories']), [self.category.slug])

    def test_video_detail_404_unless_published(self):
        for status in STATUSES:
            with self.subTest(status=status):
                response = self.client.get(reverse('public-video-detail', args=[f'video-{status}']))
                self.assertEqual(response.status_code, 200 if status == 'published' else 404)

    def test_blog_detail_404_unless_published(self):
        for status in STATUSES:
            with self.subTest(status=status):
                response = self.client.get(reverse('public-blog-detail', args=[f'blog-{status}']))
                self.assertEqual(response.status_code, 200 if status == 'published' else 404)

    def test_related_lists_only_published(self):
        other = make_video(self.author, status='published', category=self.category, title='Video other')
        other_blog = make_blog(self.author, status='published', category=self.category, title='Blog other')

        data = self.client.get(reverse('public-video-detail', args=['video-published'])).data
        self.assertEqual(data['video']['slug'], 'video-published')
        self.assertEqual(slug_list(data['related']), [other.slug])

        data = self.client.get(reverse('public-blog-detail', args=['blog-published'])).data
        self.assertEqual(slug_list(data['related']), [other_blog.slug])

    def test_no_emails_or_internal_review_fields_anywhere(self):
        private_emails = [self.author.email, self.reviewer.email, self.category.created_by.email]
        for url in self.all_list_urls:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                body = json.dumps(response.json())

                self.assertIsNone(EMAIL_RE.search(body), f'email address in {url}')
                for email in private_emails:
                    self.assertNotIn(email, body)
                self.assertNotIn(SECRET_NOTE, body)
                leaked = INTERNAL_KEYS & set(all_keys(response.json()))
                self.assertFalse(leaked, f'internal fields {leaked} in {url}')

    def test_contributor_shown_by_name_only(self):
        item = self.client.get(reverse('public-blog-list')).data['results'][0]
        self.assertEqual(item['contributor_name'], 'Aroha Writer')


class PublicCategoryTests(PublicContentFixture):

    def assert_category_hidden(self, slug):
        """Inactive categories: not listed anywhere, and the detail page is a 404."""
        self.assertNotIn(slug, slug_list(self.client.get(reverse('public-category-list')).data))
        self.assertNotIn(slug, slug_list(self.client.get(reverse('public-home')).data['categories']))
        self.assertNotIn(slug, slug_list(self.client.get(reverse('public-sitemap')).data['categories']))
        self.assertEqual(self.client.get(reverse('public-category-detail', args=[slug])).status_code, 404)

    def assert_listed_but_not_in_sitemap(self, slug):
        """Active with nothing published: shown on the site (counts 0), kept out of the sitemap."""
        self.assertIn(slug, slug_list(self.client.get(reverse('public-category-list')).data))
        self.assertIn(slug, slug_list(self.client.get(reverse('public-home')).data['categories']))
        self.assertNotIn(slug, slug_list(self.client.get(reverse('public-sitemap')).data['categories']))
        response = self.client.get(reverse('public-category-detail', args=[slug]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual((response.data['video_count'], response.data['blog_count']), (0, 0))

    def test_category_with_published_content_is_listed(self):
        response = self.client.get(reverse('public-category-detail', args=[self.category.slug]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual((response.data['video_count'], response.data['blog_count']), (1, 1))

    def test_category_with_published_content_is_in_sitemap(self):
        self.assertIn(self.category.slug, slug_list(self.client.get(reverse('public-sitemap')).data['categories']))

    def test_empty_category_listed_but_not_in_sitemap(self):
        empty = make_category(name='Empty')
        self.assert_listed_but_not_in_sitemap(empty.slug)

    def test_category_with_only_unpublished_content_listed_with_zero_counts(self):
        category = make_category(name='Drafty')
        for status in ('draft', 'pending', 'changes_requested', 'rejected', 'archived'):
            make_video(self.author, status=status, category=category)
            make_blog(self.author, status=status, category=category)
        self.assert_listed_but_not_in_sitemap(category.slug)

    def test_inactive_category_hidden_even_with_published_content(self):
        inactive = make_category(name='Retired', is_active=False)
        make_video(self.author, status='published', category=inactive)
        make_blog(self.author, status='published', category=inactive)
        self.assert_category_hidden(inactive.slug)

    def test_counts_only_published(self):
        make_video(self.author, status='published', category=self.category)
        [category] = self.client.get(reverse('public-category-list')).data
        self.assertEqual((category['video_count'], category['blog_count']), (2, 1))


class PaginationAndFilterTests(UnboxAPITestCase):

    def setUp(self):
        super().setUp()
        self.author = make_user()
        self.coast = make_category(name='Coast')
        self.food = make_category(name='Food')
        start = timezone.now() - timedelta(days=30)
        self.coast_videos = [
            make_video(self.author, status='published', category=self.coast, published_at=start + timedelta(hours=i))
            for i in range(15)
        ]
        self.food_video = make_video(self.author, status='published', category=self.food)
        make_video(self.author, status='draft', category=self.coast)
        self.coast_blogs = [make_blog(self.author, status='published', category=self.coast) for _ in range(3)]
        make_blog(self.author, status='published', category=self.food)

    def test_video_pages(self):
        first = self.client.get(reverse('public-video-list')).data
        self.assertEqual(first['count'], 16)
        self.assertEqual(len(first['results']), 12)
        self.assertIsNotNone(first['next'])

        second = self.client.get(reverse('public-video-list'), {'page': 2}).data
        self.assertEqual(len(second['results']), 4)
        self.assertIsNone(second['next'])
        self.assertFalse(set(slug_list(first['results'])) & set(slug_list(second['results'])))

    def test_page_size_and_out_of_range(self):
        data = self.client.get(reverse('public-video-list'), {'page_size': 5}).data
        self.assertEqual(len(data['results']), 5)
        self.assertEqual(self.client.get(reverse('public-video-list'), {'page': 99}).status_code, 404)

    def test_newest_first(self):
        results = self.client.get(reverse('public-video-list'), {'category': self.coast.slug, 'page_size': 50}).data['results']
        expected = [video.slug for video in sorted(self.coast_videos, key=lambda v: v.published_at, reverse=True)]
        self.assertEqual(slug_list(results), expected)

    def test_category_filter(self):
        data = self.client.get(reverse('public-video-list'), {'category': self.food.slug}).data
        self.assertEqual(slug_list(data['results']), [self.food_video.slug])

        data = self.client.get(reverse('public-blog-list'), {'category': self.coast.slug}).data
        self.assertEqual(sorted(slug_list(data['results'])), sorted(b.slug for b in self.coast_blogs))

        data = self.client.get(reverse('public-video-list'), {'category': 'no-such-category'}).data
        self.assertEqual(data['count'], 0)


class VideoPlayerTests(UnboxAPITestCase):

    def setUp(self):
        super().setUp()
        self.author = make_user()

    def test_upload_plays_from_cloudfront(self):
        video = make_video(self.author, status='published', source_type='upload')
        response = self.client.get(reverse('public-video-detail', args=[video.slug]))
        player = response.data['video']['player']

        asset = video.media_asset
        self.assertEqual(player['type'], 'file')
        self.assertEqual(player['mp4_url'], f'{CDN}/{asset.variants["mp4"]}')
        self.assertEqual(player['poster_url'], f'{CDN}/{asset.variants["poster"]}')
        self.assertTrue(player['mp4_url'].startswith(settings.MEDIA_CDN_URL + '/'))
        self.assertEqual((player['width'], player['height']), (720, 1280))
        self.assertTrue(response.data['video']['is_vertical'])

        body = response.content.decode()
        self.assertNotIn('s3.amazonaws.com', body)
        self.assertNotIn('X-Amz-', body)  # never a presigned link
        self.assertNotIn('public/', player['mp4_url'])

    def test_thumbnails_use_cloudfront(self):
        video = make_video(self.author, status='published', source_type='upload')
        thumbnail = self.client.get(reverse('public-video-list')).data['results'][0]['thumbnail']
        self.assertEqual(thumbnail['url'], f'{CDN}/2026/01/{video.thumbnail.id}-large.webp')
        self.assertTrue(thumbnail['thumbnail_url'].startswith(CDN + '/'))

    def test_embed_player(self):
        video = make_video(self.author, status='published', source_type='embed')
        player = self.client.get(reverse('public-video-detail', args=[video.slug])).data['video']['player']
        self.assertEqual(player, {
            'type': 'embed',
            'provider': 'youtube',
            'url': 'https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ',
        })


class NoAuthNoCsrfTests(UnboxAPITestCase):

    def test_auth_cookies_are_ignored_and_no_csrf_needed(self):
        author = make_user()
        make_video(author, status='published')
        draft = make_video(author, status='draft')
        admin = make_super_admin()

        for cookie_owner in (None, author, admin):
            client = csrf_client()
            client.cookies[settings.AUTH_COOKIE_ACCESS] = 'not-a-valid-token'
            if cookie_owner:
                login(client, cookie_owner)
            for name in ('public-home', 'public-video-list', 'public-blog-list',
                         'public-category-list', 'public-sitemap'):
                with self.subTest(user=cookie_owner, url=name):
                    self.assertEqual(client.get(reverse(name)).status_code, 200)

            # signed in as the author or an admin, drafts are still private
            response = client.get(reverse('public-video-detail', args=[draft.slug]))
            self.assertEqual(response.status_code, 404)

    def test_cache_control_header(self):
        author = make_user()
        video = make_video(author, status='published')
        blog = make_blog(author, status='published', category=video.category)
        urls = [
            reverse('public-home'), reverse('public-video-list'), reverse('public-blog-list'),
            reverse('public-category-list'), reverse('public-category-detail', args=[video.category.slug]),
            reverse('public-sitemap'), reverse('public-video-detail', args=[video.slug]),
            reverse('public-blog-detail', args=[blog.slug]),
        ]
        for url in urls:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                parts = {part.strip() for part in response['Cache-Control'].split(',')}
                self.assertEqual(parts, {'public', 'max-age=60'})

    def test_errors_are_never_cached(self):
        responses = [
            self.client.get(reverse('public-video-detail', args=['no-such-video'])),
            self.client.get(reverse('public-blog-detail', args=['no-such-blog'])),
            self.client.get(reverse('public-category-detail', args=['no-such-category'])),
            self.client.get(reverse('public-video-list'), {'page': 99}),
        ]
        with throttle_rates(public='1/minute'):
            self.client.get(reverse('public-home'))
            responses.append(self.client.get(reverse('public-home')))
            responses.append(self.client.get(reverse('public-video-list')))

        for response in responses:
            with self.subTest(url=response.request['PATH_INFO'], status=response.status_code):
                self.assertIn(response.status_code, (404, 429))
                self.assertEqual(response['Cache-Control'], 'no-store')


@override_settings(PUBLIC_SITE_API_KEY='site-key-123')
class PublicThrottleTests(UnboxAPITestCase):
    URL_NAMES = ('public-home', 'public-video-list', 'public-sitemap')

    def get(self, name='public-home', **headers):
        return self.client.get(reverse(name), headers=headers)

    def test_limit_applies_without_key(self):
        with throttle_rates(public='3/minute'):
            codes = [self.get().status_code for _ in range(4)]
        self.assertEqual(codes, [200, 200, 200, 429])

    def test_limit_is_shared_across_endpoints(self):
        with throttle_rates(public='3/minute'):
            codes = [self.get(name).status_code for name in self.URL_NAMES + ('public-blog-list',)]
        self.assertEqual(codes, [200, 200, 200, 429])

    def test_site_key_skips_limit(self):
        with throttle_rates(public='3/minute'):
            codes = {self.get(**{'X-Unbox-Site-Key': 'site-key-123'}).status_code for _ in range(10)}
        self.assertEqual(codes, {200})

    def test_wrong_key_is_limited(self):
        with throttle_rates(public='3/minute'):
            codes = [self.get(**{'X-Unbox-Site-Key': 'wrong-key'}).status_code for _ in range(4)]
        self.assertEqual(codes[-1], 429)

    @override_settings(PUBLIC_SITE_API_KEY='')
    def test_empty_configured_key_never_skips(self):
        with throttle_rates(public='2/minute'):
            codes = [self.get(**{'X-Unbox-Site-Key': ''}).status_code for _ in range(3)]
        self.assertEqual(codes[-1], 429)

    def test_non_ascii_key_is_not_a_server_error(self):
        client = APIClient(raise_request_exception=False)
        with throttle_rates(public='3/minute'):
            response = client.get(reverse('public-home'), headers={'X-Unbox-Site-Key': 'clé-ünïcode'})
        self.assertIn(response.status_code, (200, 429), 'a non-ASCII site key header must not cause a 500')
