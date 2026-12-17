"""
Authors edit their own items while they're in review: the item stays pending,
and the reviewer sees it was edited after submission.
"""

from unittest import mock

from django.urls import reverse

from apps.blogs.models import Blog
from apps.blogs.views import BlogDetailView
from apps.core.tests.helpers import (
    UnboxAPITestCase, make_admin, make_blog, make_image, make_user, make_video, make_video_asset,
)
from apps.media_assets.models import Media_asset
from apps.media_assets.services import refresh_video_processing
from apps.moderation.models import ContentActivity
from apps.moderation.services import perform_transition
from apps.notifications.models import Notification


class EditInReviewTestCase(UnboxAPITestCase):

    def setUp(self):
        super().setUp()
        self.author = make_user()
        self.admin = make_admin()

    def patch_blog(self, blog, user, data):
        self.login(user)
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.patch(reverse('blogs', args=[blog.pk]), data, format='json')


class AuthorEditsPendingTests(EditInReviewTestCase):

    def test_author_edits_pending_item_which_stays_pending_and_is_marked(self):
        blog = make_blog(self.author, status='pending')

        response = self.patch_blog(blog, self.author, {'title': 'Better title'})

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['status'], 'pending')
        self.assertIsNotNone(response.data['edited_after_submission_at'])
        blog.refresh_from_db()
        self.assertEqual((blog.title, blog.status), ('Better title', 'pending'))
        self.assertIsNotNone(blog.edited_after_submission_at)

    def test_the_edit_is_logged(self):
        blog = make_blog(self.author, status='pending')
        self.patch_blog(blog, self.author, {'title': 'Better title', 'excerpt': 'New excerpt.'})

        activity = ContentActivity.for_content(blog).get()
        self.assertEqual(
            (activity.action, activity.actor, activity.from_status, activity.to_status, activity.note),
            ('edited', self.author, 'pending', 'pending', 'Edited after submission.'),
        )
        self.assertEqual(activity.changed_fields, ['excerpt', 'title'])
        self.assertFalse(Notification.objects.exists())   # the marker is enough for admins

    def test_saving_without_changes_marks_nothing(self):
        blog = make_blog(self.author, status='pending')
        self.patch_blog(blog, self.author, {'title': blog.title})
        blog.refresh_from_db()
        self.assertIsNone(blog.edited_after_submission_at)
        self.assertFalse(ContentActivity.for_content(blog).exists())

    def test_drafts_are_not_marked_or_logged(self):
        blog = make_blog(self.author, status='draft')
        self.patch_blog(blog, self.author, {'title': 'Better title'})
        blog.refresh_from_db()
        self.assertIsNone(blog.edited_after_submission_at)
        self.assertFalse(ContentActivity.for_content(blog).exists())

    def test_required_fields_still_cannot_be_removed(self):
        blog = make_blog(self.author, status='pending')
        response = self.patch_blog(blog, self.author, {'cover_image': None})
        self.assertEqual(response.status_code, 400)
        self.assertIn('cover_image', response.data)

    def test_author_still_cannot_delete_a_pending_item(self):
        blog = make_blog(self.author, status='pending')
        self.login(self.author)
        self.assertEqual(self.client.delete(reverse('blogs', args=[blog.pk])).status_code, 403)

    def test_author_can_upload_a_new_file_while_in_review(self):
        video = make_video(self.author, status='pending', source_type='upload')
        self.login(self.author)
        with mock.patch('apps.media_assets.storage.create_multipart_upload', return_value='upload-1'):
            response = self.client.post(reverse('media-video-upload-start'), {
                'video': str(video.pk), 'file_name': 'new.mp4', 'file_size': 1024, 'mime_type': 'video/mp4',
            }, format='json')
        self.assertEqual(response.status_code, 201, response.data)


class OthersTests(EditInReviewTestCase):

    def test_another_contributor_is_still_denied(self):
        blog = make_blog(self.author, status='pending')
        response = self.patch_blog(blog, make_user(), {'title': 'Not mine'})
        self.assertEqual(response.status_code, 404)   # not even visible to them

    def test_admin_edits_are_unchanged(self):
        blog = make_blog(self.author, status='pending')

        response = self.patch_blog(blog, self.admin, {'title': 'Admin fix'})

        self.assertEqual(response.status_code, 200)
        blog.refresh_from_db()
        self.assertIsNone(blog.edited_after_submission_at)   # only the author's edits
        activity = ContentActivity.for_content(blog).get()
        self.assertEqual((activity.actor, activity.note), (self.admin, ''))
        self.assertEqual(Notification.objects.get().recipient, self.author)


class MarkerLifecycleTests(EditInReviewTestCase):

    def test_submitting_again_clears_the_marker(self):
        blog = make_blog(self.author, status='pending')
        self.patch_blog(blog, self.author, {'title': 'Edited'})

        perform_transition(blog, self.author, 'withdraw')
        blog.refresh_from_db()
        self.assertIsNone(blog.edited_after_submission_at)

        Blog.objects.filter(pk=blog.pk).update(edited_after_submission_at='2026-01-01T00:00:00Z')
        perform_transition(blog, self.author, 'submit')
        blog.refresh_from_db()
        self.assertIsNone(blog.edited_after_submission_at)

    def test_review_queue_shows_the_marker(self):
        edited = make_blog(self.author, status='pending')
        untouched = make_video(self.author, status='pending')
        self.patch_blog(edited, self.author, {'title': 'Edited'})

        self.login(self.admin)
        results = self.client.get(reverse('review-queue')).data['results']
        marker = {entry['item']['id']: entry['item']['edited_after_submission_at'] for entry in results}
        self.assertIsNotNone(marker[str(edited.pk)])
        self.assertIsNone(marker[str(untouched.pk)])


class StaleSaveTests(EditInReviewTestCase):

    def test_an_edit_does_not_undo_a_publish_that_happened_meanwhile(self):
        blog = make_blog(self.author, status='pending')
        stale = Blog.objects.get(pk=blog.pk)            # the author's copy, loaded before the publish
        perform_transition(blog, self.admin, 'publish')

        with mock.patch.object(BlogDetailView, 'get_object', return_value=stale):
            response = self.patch_blog(blog, self.author, {'title': 'Late edit'})

        self.assertEqual(response.status_code, 409)
        self.assertIn('now published', str(response.data['detail']))
        blog.refresh_from_db()
        self.assertEqual((blog.status, blog.title == 'Late edit'), ('published', False))


class OtherChangesInReviewTests(EditInReviewTestCase):

    def test_authors_new_file_swapping_in_marks_the_video(self):
        video = make_video(self.author, status='pending', source_type='upload')
        new = make_video_asset(self.author, status=Media_asset.Status.PROCESSING, processing_job_id='j', duration=None)
        video.pending_media_asset = new
        video.save()
        job = {'Status': 'COMPLETE', 'OutputGroupDetails': [{'OutputDetails': [{
            'DurationInMs': 20000, 'VideoDetails': {'WidthInPx': 720, 'HeightInPx': 1280}}]}]}

        with mock.patch('apps.media_assets.transcoding.get_job', return_value=job), \
                mock.patch('apps.media_assets.storage.get_object_size', return_value=10):
            refresh_video_processing(new, force=True)

        video.refresh_from_db()
        self.assertEqual(video.media_asset, new)
        self.assertIsNotNone(video.edited_after_submission_at)
        activity = ContentActivity.for_content(video).get()
        self.assertEqual((activity.actor, activity.changed_fields), (self.author, ['media_asset']))
        self.assertTrue(activity.note.startswith('Edited after submission'))

    def test_author_deleting_the_image_marks_the_item(self):
        image = make_image(self.author)
        blog = make_blog(self.author, status='pending', cover_image=image)
        self.login(self.author)
        with mock.patch('apps.media_assets.storage.delete_objects'), \
                mock.patch('apps.media_assets.storage.invalidate_cdn'), \
                self.captureOnCommitCallbacks(execute=True):
            self.client.delete(reverse('media-detail', args=[image.pk]))
        blog.refresh_from_db()
        self.assertIsNotNone(blog.edited_after_submission_at)

    def test_admin_deleting_the_image_does_not(self):
        image = make_image(self.admin)
        blog = make_blog(self.author, status='pending', cover_image=image)
        self.login(self.admin)
        with mock.patch('apps.media_assets.storage.delete_objects'), \
                mock.patch('apps.media_assets.storage.invalidate_cdn'), \
                self.captureOnCommitCallbacks(execute=True):
            self.client.delete(reverse('media-detail', args=[image.pk]))
        blog.refresh_from_db()
        self.assertIsNone(blog.edited_after_submission_at)
