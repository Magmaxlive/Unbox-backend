"""
Deleting an image from the media library: who may, what happens to the blogs
and videos using it, and the files. S3 and CloudFront are mocked.
"""

from unittest import mock

from botocore.exceptions import ClientError
from django.core import mail
from django.urls import reverse

from apps.core.tests.helpers import (
    UnboxAPITestCase, make_admin, make_blog, make_image, make_user, make_video, make_video_asset,
)
from apps.media_assets.models import Media_asset
from apps.moderation.models import ContentActivity
from apps.notifications.models import Notification

BLOG_TAGS = ['blogs', 'home', 'categories', 'sitemap']


class ImageDeleteTestCase(UnboxAPITestCase):

    def setUp(self):
        super().setUp()
        self.author = make_user()
        self.other = make_user()
        self.admin = make_admin()

        self.s3_delete = self.patch('apps.media_assets.storage.delete_objects')
        self.invalidate = self.patch('apps.media_assets.storage.invalidate_cdn')
        self.revalidate = self.patch('apps.public.signals.revalidate_public_site')

    def patch(self, target):
        patcher = mock.patch(target)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def delete(self, asset, user):
        self.login(user)
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.delete(reverse('media-detail', args=[asset.pk]))

    def usage(self, asset, user):
        self.login(user)
        return self.client.get(reverse('media-usage', args=[asset.pk]))


class DeletePermissionTests(ImageDeleteTestCase):

    def test_contributor_deletes_own_image_whatever_uses_it(self):
        image = make_image(self.author)
        own = make_blog(self.author, status='draft', cover_image=image)
        # an admin put the author's image on someone else's published video
        others = make_video(self.other, status='published', thumbnail=image)

        response = self.delete(image, self.author)

        self.assertEqual(response.status_code, 204)
        self.assertFalse(Media_asset.objects.filter(pk=image.pk).exists())
        own.refresh_from_db()
        others.refresh_from_db()
        self.assertEqual((own.cover_image, others.thumbnail), (None, None))

    def test_contributor_cannot_delete_someone_elses_image(self):
        image = make_image(self.other)
        response = self.delete(image, self.author)
        self.assertEqual(response.status_code, 404)
        self.assertTrue(Media_asset.objects.filter(pk=image.pk).exists())
        self.s3_delete.assert_not_called()

    def test_admin_deletes_any_image(self):
        image = make_image(self.author)
        self.assertEqual(self.delete(image, self.admin).status_code, 204)
        self.assertFalse(Media_asset.objects.filter(pk=image.pk).exists())

    def test_video_files_are_refused(self):
        for user in (self.author, self.admin):
            with self.subTest(user=user.role):
                asset = make_video_asset(self.author)
                response = self.delete(asset, user)
                self.assertEqual(response.status_code, 400)
                self.assertIn('Only images', str(response.data['detail']))
                self.assertTrue(Media_asset.objects.filter(pk=asset.pk).exists())
        self.s3_delete.assert_not_called()

    def test_images_in_any_state_can_be_deleted(self):
        for status in (Media_asset.Status.UPLOADING, Media_asset.Status.FAILED):
            with self.subTest(status=status):
                image = make_image(self.author, status=status)
                self.assertEqual(self.delete(image, self.author).status_code, 204)


class DeleteEffectsTests(ImageDeleteTestCase):

    def test_items_keep_their_status(self):
        image = make_image(self.author)
        items = [
            make_blog(self.author, status=status, cover_image=image)
            for status in ('draft', 'pending', 'published', 'rejected', 'archived')
        ] + [make_video(self.author, status='published', thumbnail=image)]

        self.delete(image, self.admin)

        for item in items:
            before = item.status
            item.refresh_from_db()
            self.assertEqual(item.status, before)
            self.assertIsNone(getattr(item, 'cover_image_id', None) or getattr(item, 'thumbnail_id', None))

    def test_published_items_refresh_the_public_site(self):
        image = make_image(self.author)
        make_blog(self.author, status='published', cover_image=image)
        make_video(self.author, status='draft', thumbnail=image)
        self.revalidate.reset_mock()

        self.delete(image, self.author)

        # save() per item: only the published blog refreshes the site
        self.revalidate.assert_called_once_with(BLOG_TAGS)

    def test_files_are_deleted_after_commit(self):
        image = make_image(self.author)
        large, thumb = image.variants['large']['key'], image.variants['thumb']['key']
        self.login(self.author)

        with self.captureOnCommitCallbacks() as callbacks:
            response = self.client.delete(reverse('media-detail', args=[image.pk]))
        self.assertEqual(response.status_code, 204)
        self.s3_delete.assert_not_called()   # nothing touches S3 before the commit

        for callback in callbacks:
            callback()

        self.s3_delete.assert_called_once()
        self.assertCountEqual(self.s3_delete.call_args.args[0], [image.storage_key, large, thumb])
        # the CDN keeps images for a year: its copies are invalidated
        self.assertCountEqual(self.invalidate.call_args.args[0], [large, thumb])

    def test_s3_failure_is_logged_not_raised(self):
        self.s3_delete.side_effect = ClientError({'Error': {'Code': 'InternalError'}}, 'DeleteObjects')
        image = make_image(self.author)
        with self.assertLogs('apps.media_assets.services', 'ERROR'):
            response = self.delete(image, self.author)
        self.assertEqual(response.status_code, 204)
        self.assertFalse(Media_asset.objects.filter(pk=image.pk).exists())

    def test_each_item_is_logged(self):
        image = make_image(self.author)
        blog = make_blog(self.author, cover_image=image)
        video = make_video(self.author, thumbnail=image)

        self.delete(image, self.admin)

        for item, field in ((blog, 'cover_image'), (video, 'thumbnail')):
            activity = ContentActivity.for_content(item).get()
            self.assertEqual(
                (activity.action, activity.actor, activity.changed_fields),
                ('image_removed', self.admin, [field]),
            )


class DeleteNotificationTests(ImageDeleteTestCase):

    def test_authors_are_told_in_app_only(self):
        image = make_image(self.admin)
        draft = make_blog(self.author, status='draft', cover_image=image)
        published = make_video(self.other, status='published', thumbnail=image)

        self.delete(image, self.admin)

        by_recipient = {n.recipient: n for n in Notification.objects.all()}
        self.assertEqual(set(by_recipient), {self.author, self.other})

        note = by_recipient[self.author]
        self.assertEqual(note.kind, 'image_removed')
        self.assertEqual(note.title, f'The image for "{draft.title}" was deleted')
        self.assertEqual(note.message, 'Add a new one.')
        self.assertEqual(note.link, f'/blogs/{draft.pk}/edit')   # the author can add one now
        # a contributor can't edit a published video: link to the item instead
        self.assertEqual(by_recipient[self.other].link, f'/videos?view={published.pk}')

        self.assertEqual(mail.outbox, [])

    def test_no_notification_for_your_own_items(self):
        image = make_image(self.author)
        make_blog(self.author, cover_image=image)
        self.delete(image, self.author)
        self.assertFalse(Notification.objects.exists())


class UsageTests(ImageDeleteTestCase):

    def test_lists_blogs_and_videos_with_counts(self):
        image = make_image(self.author)
        blog = make_blog(self.author, status='published', cover_image=image)
        video = make_video(self.author, status='draft', thumbnail=image)
        make_blog(self.author, cover_image=make_image(self.author))   # another image

        data = self.usage(image, self.author).data

        self.assertEqual((data['total'], data['published'], data['hidden_count']), (2, 1, 0))
        self.assertCountEqual(data['items'], [
            {'kind': 'blog', 'id': str(blog.pk), 'title': blog.title, 'status': 'published', 'field': 'cover_image'},
            {'kind': 'video', 'id': str(video.pk), 'title': video.title, 'status': 'draft', 'field': 'thumbnail'},
        ])

    def test_items_you_cannot_open_are_counted_not_named(self):
        image = make_image(self.admin)
        make_blog(self.author, status='draft', cover_image=image)        # admins don't see others' drafts
        visible = make_video(self.author, status='pending', thumbnail=image)

        data = self.usage(image, self.admin).data

        self.assertEqual((data['total'], data['hidden_count']), (2, 1))
        self.assertEqual([item['id'] for item in data['items']], [str(visible.pk)])

    def test_unused_image(self):
        data = self.usage(make_image(self.author), self.author).data
        self.assertEqual(data, {'total': 0, 'published': 0, 'items': [], 'hidden_count': 0})

    def test_contributor_cannot_see_usage_of_others_images(self):
        self.assertEqual(self.usage(make_image(self.other), self.author).status_code, 404)


class ItemsWithoutAnImageTests(ImageDeleteTestCase):
    """What an item that lost its image can and can't do."""

    def test_admin_publishing_a_pending_item_without_an_image_is_refused(self):
        image = make_image(self.author)
        video = make_video(self.author, status='pending', thumbnail=image)
        blog = make_blog(self.author, status='pending', cover_image=image)
        self.delete(image, self.author)

        self.login(self.admin)
        response = self.client.post(reverse('video-publish', args=[video.pk]))
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['thumbnail'], 'Add a thumbnail before publishing.')

        response = self.client.post(reverse('blog-publish', args=[blog.pk]))
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['cover_image'], 'Add a cover image before publishing.')

        video.refresh_from_db()
        self.assertEqual(video.status, 'pending')

    def test_submitting_still_says_submitting(self):
        video = make_video(self.author, status='draft', thumbnail=None)
        self.login(self.author)
        response = self.client.post(reverse('video-submit', args=[video.pk]))
        self.assertEqual(response.data['thumbnail'], 'Add a thumbnail before submitting.')

    def test_published_items_without_an_image_can_still_be_edited(self):
        video = make_video(self.author, status='published', thumbnail=None)
        blog = make_blog(self.author, status='published', cover_image=None)
        self.login(self.admin)

        # the dashboard sends the empty image back with the other fields
        response = self.client.patch(reverse('video-detail', args=[video.pk]),
                                     {'title': 'New title', 'thumbnail': None}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        response = self.client.patch(reverse('blogs', args=[blog.pk]),
                                     {'title': 'New title', 'cover_image': None}, format='json')
        self.assertEqual(response.status_code, 200, response.data)

        video.refresh_from_db()
        self.assertEqual((video.title, video.status), ('New title', 'published'))

    def test_a_published_image_still_cannot_be_removed_by_editing(self):
        video = make_video(self.author, status='published')
        self.login(self.admin)
        response = self.client.patch(reverse('video-detail', args=[video.pk]),
                                     {'thumbnail': None}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn('thumbnail', response.data)

    def test_public_api_returns_null_images(self):
        video = make_video(self.author, status='published', thumbnail=None)
        blog = make_blog(self.author, status='published', cover_image=None)

        home = self.client.get(reverse('public-home')).data
        self.assertIsNone(home['latest_videos'][0]['thumbnail'])
        self.assertIsNone(home['latest_blogs'][0]['cover_image'])

        self.assertIsNone(self.client.get(reverse('public-video-list')).data['results'][0]['thumbnail'])
        self.assertIsNone(self.client.get(reverse('public-blog-list')).data['results'][0]['cover_image'])
        self.assertIsNone(self.client.get(reverse('public-video-detail', args=[video.slug])).data['video']['thumbnail'])
        self.assertIsNone(self.client.get(reverse('public-blog-detail', args=[blog.slug])).data['blog']['cover_image'])
