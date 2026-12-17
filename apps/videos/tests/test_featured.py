"""Featured videos: the admin list, the home page's 4, expiry, and revalidation."""

from datetime import timedelta
from unittest import mock

from django.urls import reverse
from django.utils import timezone

from apps.core.tests.helpers import UnboxAPITestCase, make_admin, make_user, make_video
from apps.videos.models import Video


class FeaturedTestCase(UnboxAPITestCase):

    def setUp(self):
        super().setUp()
        self.admin = make_admin()
        self.author = make_user()
        self.revalidate = mock.patch('apps.videos.featured.revalidate_public_site').start()
        mock.patch('apps.public.signals.revalidate_public_site').start()
        self.addCleanup(mock.patch.stopall)
        # published oldest to newest: v0 is the oldest
        now = timezone.now()
        self.videos = []
        for n in range(6):
            video = make_video(self.author, status='published', title=f'Video {n}')
            Video.objects.filter(pk=video.pk).update(published_at=now - timedelta(days=10 - n))
            self.videos.append(video)

    def feature(self, video, user=None, **data):
        self.login(user or self.admin)
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(reverse('video-feature', args=[video.pk]), data, format='json')

    def unfeature(self, video):
        self.login(self.admin)
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.delete(reverse('video-feature', args=[video.pk]))

    def home_titles(self):
        self.client.logout()
        return [row['title'] for row in self.client.get(reverse('public-home')).data['featured_videos']]


class HomeTests(FeaturedTestCase):

    def test_latest_when_nothing_is_featured(self):
        self.assertEqual(self.home_titles(), ['Video 5', 'Video 4', 'Video 3', 'Video 2'])

    def test_featured_first_in_order_then_filled_without_duplicates(self):
        self.feature(self.videos[0])
        self.feature(self.videos[4])
        self.assertEqual(self.home_titles(), ['Video 0', 'Video 4', 'Video 5', 'Video 3'])

    def test_never_more_than_four(self):
        for video in self.videos[:5]:
            self.feature(video)
        self.assertEqual(self.home_titles(), ['Video 0', 'Video 1', 'Video 2', 'Video 3'])

    def test_expired_counts_as_not_featured(self):
        self.feature(self.videos[0], featured_until=(timezone.now() + timedelta(hours=1)).isoformat())
        self.assertEqual(self.home_titles()[0], 'Video 0')
        with mock.patch('apps.videos.featured.timezone.now', return_value=timezone.now() + timedelta(hours=2)):
            self.assertEqual(self.home_titles(), ['Video 5', 'Video 4', 'Video 3', 'Video 2'])

    def test_latest_videos_is_unchanged(self):
        self.feature(self.videos[0])
        self.client.logout()
        latest = [row['title'] for row in self.client.get(reverse('public-home')).data['latest_videos']]
        self.assertEqual(latest, ['Video 5', 'Video 4', 'Video 3', 'Video 2'])

    def test_nothing_internal_reaches_the_public_api(self):
        self.feature(self.videos[0], featured_until=(timezone.now() + timedelta(days=1)).isoformat())
        self.client.logout()
        row = self.client.get(reverse('public-home')).data['featured_videos'][0]
        self.assertFalse({'is_featured', 'featured_order', 'featured_until', 'id'} & set(row))


class AdminApiTests(FeaturedTestCase):

    def test_admins_only(self):
        video = self.videos[0]
        self.assertEqual(self.feature(video, user=self.author).status_code, 403)
        self.login(self.author)
        self.assertEqual(self.client.get(reverse('video-featured')).status_code, 403)
        self.assertEqual(self.client.delete(reverse('video-feature', args=[video.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse('video-featured-reorder'), {'ids': [str(video.pk)]},
                                          format='json').status_code, 403)

    def test_contributors_cannot_set_it_through_the_video(self):
        draft = make_video(self.author, status='draft')
        self.login(self.author)
        self.client.patch(reverse('video-detail', args=[draft.pk]), {'is_featured': True, 'featured_order': 0}, format='json')
        draft.refresh_from_db()
        self.assertFalse(draft.is_featured)

    def test_only_published_videos(self):
        for status in ('draft', 'pending', 'changes_requested', 'rejected', 'archived'):
            with self.subTest(status=status):
                video = make_video(self.author, status=status)
                response = self.feature(video)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(str(response.data['detail']), 'Only published videos can be featured.')

    def test_add_goes_to_the_end_and_lists_what_the_home_shows(self):
        self.feature(self.videos[2])
        response = self.feature(self.videos[1])
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual([row['title'] for row in response.data['featured']], ['Video 2', 'Video 1'])
        self.assertEqual([row['title'] for row in response.data['home']], ['Video 2', 'Video 1', 'Video 5', 'Video 4'])
        self.assertEqual(response.data['home_count'], 4)

    def test_end_date_must_be_in_the_future(self):
        response = self.feature(self.videos[0], featured_until=(timezone.now() - timedelta(minutes=1)).isoformat())
        self.assertEqual(response.status_code, 400)
        self.assertIn('featured_until', response.data)

    def test_change_and_clear_the_end_date(self):
        self.feature(self.videos[0])
        until = timezone.now() + timedelta(days=3)
        self.login(self.admin)
        url = reverse('video-feature', args=[self.videos[0].pk])
        response = self.client.patch(url, {'featured_until': until.isoformat()}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.videos[0].refresh_from_db()
        self.assertEqual(self.videos[0].featured_until, until)
        self.client.patch(url, {'featured_until': None}, format='json')
        self.videos[0].refresh_from_db()
        self.assertIsNone(self.videos[0].featured_until)

    def test_expired_ones_stay_listed_for_admins(self):
        self.feature(self.videos[0], featured_until=(timezone.now() + timedelta(hours=1)).isoformat())
        self.login(self.admin)
        with mock.patch('apps.videos.featured.timezone.now', return_value=timezone.now() + timedelta(hours=2)):
            data = self.client.get(reverse('video-featured')).data
        self.assertEqual(len(data['featured']), 1)
        self.assertTrue(data['featured'][0]['is_expired'])
        self.assertNotIn('Video 0', [row['title'] for row in data['home']])

    def test_remove(self):
        self.feature(self.videos[0])
        response = self.unfeature(self.videos[0])
        self.assertEqual(response.data['featured'], [])
        self.videos[0].refresh_from_db()
        self.assertEqual((self.videos[0].is_featured, self.videos[0].featured_until), (False, None))

    def test_reorder(self):
        for video in self.videos[:3]:
            self.feature(video)
        ids = [str(self.videos[2].pk), str(self.videos[0].pk), str(self.videos[1].pk)]
        self.login(self.admin)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(reverse('video-featured-reorder'), {'ids': ids}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual([row['id'] for row in response.data['featured']], ids)
        self.assertEqual(self.home_titles()[:3], ['Video 2', 'Video 0', 'Video 1'])

    def test_reorder_needs_the_whole_current_list(self):
        for video in self.videos[:2]:
            self.feature(video)
        self.login(self.admin)
        for ids in ([str(self.videos[0].pk)], [str(self.videos[0].pk), str(self.videos[3].pk)]):
            with self.subTest(ids=ids):
                response = self.client.post(reverse('video-featured-reorder'), {'ids': ids}, format='json')
                self.assertEqual(response.status_code, 400)

    def test_every_change_revalidates_home(self):
        video = self.videos[0]
        self.feature(video)
        self.revalidate.assert_called_with(['home'])
        self.revalidate.reset_mock()

        self.login(self.admin)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.patch(reverse('video-feature', args=[video.pk]), {'featured_until': None}, format='json')
        self.revalidate.assert_called_once_with(['home'])
        self.revalidate.reset_mock()

        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse('video-featured-reorder'), {'ids': [str(video.pk)]}, format='json')
        self.revalidate.assert_called_once_with(['home'])
        self.revalidate.reset_mock()

        self.unfeature(video)
        self.revalidate.assert_called_once_with(['home'])


class LeavingPublishedTests(FeaturedTestCase):

    def test_archiving_removes_it(self):
        video = self.videos[0]
        self.feature(video, featured_until=(timezone.now() + timedelta(days=1)).isoformat())
        self.login(self.admin)
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.client.post(reverse('video-archive', args=[video.pk])).status_code, 200)
        video.refresh_from_db()
        self.assertEqual((video.is_featured, video.featured_until), (False, None))

        # restoring doesn't feature it again
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse('video-restore', args=[video.pk]))
        video.refresh_from_db()
        self.assertFalse(video.is_featured)

    def test_bulk_archive_removes_it(self):
        video = self.videos[0]
        self.feature(video)
        self.login(self.admin)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse('video-bulk-archive'), {'ids': [str(video.pk)]}, format='json')
        video.refresh_from_db()
        self.assertFalse(video.is_featured)

    def test_deleting_removes_it_from_the_home_page(self):
        video = self.videos[5]
        self.feature(video)
        self.assertEqual(self.home_titles()[0], 'Video 5')
        Video.objects.filter(pk=video.pk).update(status='archived')
        Video.objects.get(pk=video.pk).delete()
        self.assertNotIn('Video 5', self.home_titles())
