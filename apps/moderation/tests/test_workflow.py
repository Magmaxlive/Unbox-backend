"""Editorial workflow details: privacy, required checks, locked fields, perform_transition."""

from unittest import mock

from botocore.exceptions import ClientError
from django.db.models.query import QuerySet
from django.urls import reverse
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.blogs.models import Blog
from apps.core.tests.helpers import (
    UnboxAPITestCase, UnboxTestCase, make_admin, make_blog, make_category, make_image, make_user, make_video,
)
from apps.moderation.models import ContentActivity
from apps.moderation.services import perform_transition
from apps.notifications.models import Notification
from apps.videos.models import Video

Kind = Notification.Kind


class DraftPrivacyTests(UnboxAPITestCase):

    def setUp(self):
        super().setUp()
        self.author = make_user()
        self.admin = make_admin()
        self.draft = make_blog(self.author, status='draft')
        self.video_draft = make_video(self.author, status='draft')

    def test_admin_gets_404_for_someone_elses_draft(self):
        self.login(self.admin)
        urls = [
            reverse('blogs', args=[self.draft.pk]),
            reverse('blog-activity', args=[self.draft.pk]),
            reverse('video-detail', args=[self.video_draft.pk]),
            reverse('video-activity', args=[self.video_draft.pk]),
        ]
        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 404)
        for transition in ('publish', 'reject', 'archive', 'submit'):
            with self.subTest(transition=transition):
                response = self.client.post(reverse(f'blog-{transition}', args=[self.draft.pk]), {'reason': 'x'})
                self.assertEqual(response.status_code, 404)
        self.assertEqual(self.client.patch(reverse('blogs', args=[self.draft.pk]), {'title': 'x'}).status_code, 404)
        self.assertEqual(self.client.delete(reverse('blogs', args=[self.draft.pk])).status_code, 404)

    def test_drafts_missing_from_admin_lists(self):
        pending = make_blog(self.author, status='pending')
        own_draft = make_blog(self.admin, status='draft')
        self.login(self.admin)
        ids = {item['id'] for item in self.client.get(reverse('blogs')).data['results']}
        self.assertEqual(ids, {str(pending.pk), str(own_draft.pk)})
        ids = {item['id'] for item in self.client.get(reverse('video-list')).data['results']}
        self.assertNotIn(str(self.video_draft.pk), ids)

    def test_author_sees_own_draft(self):
        self.login(self.author)
        self.assertEqual(self.client.get(reverse('blogs', args=[self.draft.pk])).status_code, 200)

    def test_other_contributors_see_nothing(self):
        published = make_blog(self.author, status='published')
        self.login(make_user())
        self.assertEqual(self.client.get(reverse('blogs', args=[published.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse('blogs')).data['count'], 0)


class RejectAndSubmitChecksTests(UnboxAPITestCase):

    def setUp(self):
        super().setUp()
        self.author = make_user()
        self.admin = make_admin()

    def test_reject_needs_a_reason(self):
        blog = make_blog(self.author, status='pending')
        self.login(self.admin)
        for payload in ({}, {'reason': ''}, {'reason': '   '}):
            with self.subTest(payload=payload):
                response = self.client.post(reverse('blog-reject', args=[blog.pk]), payload, format='json')
                self.assertEqual(response.status_code, 400)
                self.assertIn('reason', response.data)
                blog.refresh_from_db()
                self.assertEqual(blog.status, 'pending')

        response = self.client.post(reverse('blog-reject', args=[blog.pk]), {'reason': ' Add sources. '}, format='json')
        self.assertEqual(response.status_code, 200)
        blog.refresh_from_db()
        self.assertEqual((blog.status, blog.rejection_reason, blog.reviewed_by), ('rejected', 'Add sources.', self.admin))

    def test_resubmitting_clears_the_old_reason(self):
        blog = make_blog(self.author, status='changes_requested', rejection_reason='Add sources.')
        perform_transition(blog, self.author, 'submit')
        blog.refresh_from_db()
        self.assertEqual((blog.status, blog.rejection_reason), ('pending', ''))
        self.assertIsNotNone(blog.submitted_at)

    def test_incomplete_blog_cannot_be_submitted(self):
        cases = {
            'category': dict(category=None),
            'cover_image': dict(cover_image=None),
            'content': dict(content='<p>&nbsp;</p>'),
        }
        self.login(self.author)
        for field, change in cases.items():
            with self.subTest(missing=field):
                blog = make_blog(self.author, status='draft')
                Blog.objects.filter(pk=blog.pk).update(**change)
                response = self.client.post(reverse('blog-submit', args=[blog.pk]))
                self.assertEqual(response.status_code, 400)
                self.assertEqual(set(response.data), {field})
                blog.refresh_from_db()
                self.assertEqual(blog.status, 'draft')

    def test_incomplete_video_cannot_be_submitted(self):
        video = make_video(self.author, status='draft', complete=False)
        self.login(self.author)
        response = self.client.post(reverse('video-submit', args=[video.pk]))
        self.assertEqual(response.status_code, 400)
        self.assertEqual(set(response.data), {'category', 'thumbnail', 'description', 'source_url'})

    def test_admin_cannot_publish_incomplete_own_draft(self):
        blog = make_blog(self.admin, status='draft', complete=False)
        with self.assertRaises(ValidationError):
            perform_transition(blog, self.admin, 'publish')

    def test_submission_errors_checked_only_when_empty(self):
        blog = make_blog(self.author, status='draft')
        with mock.patch.object(Blog, 'get_submission_errors', return_value={'x': 'nope'}) as check:
            with self.assertRaises(ValidationError):
                perform_transition(blog, self.author, 'submit')
        check.assert_called_once()
        with mock.patch.object(Blog, 'get_submission_errors', return_value={}):
            perform_transition(blog, self.author, 'submit')
        blog.refresh_from_db()
        self.assertEqual(blog.status, 'pending')


class LockedRequiredFieldsTests(UnboxAPITestCase):
    """Once pending/published/archived, required fields can be replaced but not removed."""

    def setUp(self):
        super().setUp()
        self.author = make_user()
        self.admin = make_admin()
        self.login(self.admin)

    def patch_blog(self, blog, data):
        return self.client.patch(reverse('blogs', args=[blog.pk]), data, format='json')

    def test_blog_fields_cannot_be_removed(self):
        for status in ('pending', 'published', 'archived'):
            for field in ('category', 'cover_image'):
                with self.subTest(status=status, field=field):
                    blog = make_blog(self.author, status=status)
                    response = self.patch_blog(blog, {field: None})
                    self.assertEqual(response.status_code, 400)
                    self.assertIn(field, response.data)
                    blog.refresh_from_db()
                    self.assertIsNotNone(getattr(blog, field))

    def test_blog_fields_can_be_replaced(self):
        for status in ('pending', 'published', 'archived'):
            with self.subTest(status=status):
                blog = make_blog(self.author, status=status)
                new_category = make_category()
                new_cover = make_image(self.author)
                response = self.patch_blog(blog, {'category': str(new_category.pk), 'cover_image': str(new_cover.pk)})
                self.assertEqual(response.status_code, 200, response.data)
                blog.refresh_from_db()
                self.assertEqual((blog.category, blog.cover_image), (new_category, new_cover))

    def test_drafts_may_remove_fields(self):
        self.login(self.author)
        for status in ('draft', 'changes_requested'):
            with self.subTest(status=status):
                blog = make_blog(self.author, status=status)
                response = self.patch_blog(blog, {'category': None, 'cover_image': None})
                self.assertEqual(response.status_code, 200, response.data)

    def test_video_fields_cannot_be_removed(self):
        for status in ('pending', 'published'):
            for field, value in (('thumbnail', None), ('category', None), ('source_url', '')):
                with self.subTest(status=status, field=field):
                    video = make_video(self.author, status=status)
                    response = self.client.patch(reverse('video-detail', args=[video.pk]), {field: value}, format='json')
                    self.assertEqual(response.status_code, 400)
                    self.assertIn(field, response.data)

    def test_admin_edit_is_logged_and_author_notified(self):
        blog = make_blog(self.author, status='published')
        with self.captureOnCommitCallbacks(execute=True):
            response = self.patch_blog(blog, {'title': 'Better title'})
        self.assertEqual(response.status_code, 200)
        activity = ContentActivity.for_content(blog).get(action='edited')
        self.assertEqual((activity.actor, activity.changed_fields), (self.admin, ['title']))
        self.assertTrue(Notification.objects.filter(recipient=self.author, kind=Kind.EDITED).exists())


class PerformTransitionTests(UnboxTestCase):

    def setUp(self):
        super().setUp()
        self.author = make_user()
        self.admin = make_admin()
        self.other_admin = make_admin()

    def test_rereads_the_row_under_a_lock(self):
        blog = make_blog(self.author, status='pending')
        stale = Blog.objects.get(pk=blog.pk)
        Blog.objects.filter(pk=blog.pk).update(status='published')  # someone else acted first

        original = QuerySet.select_for_update
        with mock.patch.object(QuerySet, 'select_for_update', autospec=True, side_effect=original) as lock:
            with self.assertRaises(PermissionDenied):
                perform_transition(stale, self.admin, 'reject', reason='late')  # decided on fresh state
        lock.assert_called()
        self.assertEqual(lock.call_args.args[0].model, Blog)
        blog.refresh_from_db()
        self.assertEqual(blog.status, 'published')

    def test_tracking_fields_and_activity(self):
        blog = make_blog(self.author, status='pending')
        result = perform_transition(blog, self.admin, 'publish')

        self.assertEqual((result.status, result.reviewed_by), ('published', self.admin))
        self.assertIsNotNone(result.published_at)
        first_published = result.published_at

        activity = ContentActivity.for_content(blog).first()
        self.assertEqual(
            (activity.action, activity.actor, activity.from_status, activity.to_status, activity.content_title),
            ('published', self.admin, 'pending', 'published', blog.title),
        )

        perform_transition(blog, self.admin, 'archive')
        restored = perform_transition(blog, self.admin, 'restore')
        self.assertEqual(restored.published_at, first_published)  # restore keeps the date
        self.assertEqual(
            list(ContentActivity.for_content(blog).order_by('created_at').values_list('action', flat=True)),
            ['published', 'archived', 'restored'],
        )

    def test_reject_activity_keeps_the_reason(self):
        blog = make_blog(self.author, status='pending')
        perform_transition(blog, self.admin, 'reject', reason='Too short.')
        activity = ContentActivity.for_content(blog).first()
        self.assertEqual((activity.action, activity.note), ('rejected', 'Too short.'))

    def test_withdraw_clears_submitted_at(self):
        blog = make_blog(self.author, status='pending')
        result = perform_transition(blog, self.author, 'withdraw')
        self.assertEqual((result.status, result.submitted_at), ('draft', None))

    def test_unknown_transition(self):
        with self.assertRaises(ValidationError):
            perform_transition(make_blog(self.author), self.author, 'teleport')

    def test_on_status_change_hook_is_called(self):
        blog = make_blog(self.author, status='pending')
        with mock.patch.object(Blog, 'on_status_change', autospec=True) as hook:
            perform_transition(blog, self.admin, 'publish')
        hook.assert_called_once()
        _, from_status, to_status = hook.call_args.args
        self.assertEqual((from_status, to_status), ('pending', 'published'))

    def test_hook_failure_cancels_the_transition(self):
        blog = make_blog(self.author, status='pending')
        error = ClientError({'Error': {'Code': 'AccessDenied'}}, 'CopyObject')
        with mock.patch.object(Blog, 'on_status_change', side_effect=error), \
                self.assertLogs('apps.moderation.services', 'ERROR'):
            with self.assertRaises(ValidationError):
                perform_transition(blog, self.admin, 'publish')
        blog.refresh_from_db()
        self.assertEqual(blog.status, 'pending')
        self.assertFalse(ContentActivity.for_content(blog).exists())

    def test_upload_video_files_published_and_unpublished(self):
        video = make_video(self.author, status='pending', source_type='upload')
        with mock.patch('apps.media_assets.services.publish_video_files') as publish, \
                mock.patch('apps.media_assets.services.unpublish_video_files') as unpublish:
            perform_transition(video, self.admin, 'publish')
            publish.assert_called_once_with(video.media_asset)
            perform_transition(video, self.admin, 'archive')
            unpublish.assert_called_once_with(video.media_asset)

    def test_embed_video_has_no_file_side_effects(self):
        video = make_video(self.author, status='pending', source_type='embed')
        with mock.patch('apps.media_assets.services.publish_video_files') as publish:
            perform_transition(video, self.admin, 'publish')
        publish.assert_not_called()

    def test_publish_copies_files_with_storage_mocked(self):
        video = make_video(self.author, status='pending', source_type='upload')
        with mock.patch('apps.media_assets.storage.copy_object') as copy:
            perform_transition(video, self.admin, 'publish')
        self.assertEqual(copy.call_count, 2)
        video.media_asset.refresh_from_db()
        self.assertEqual(video.media_asset.variants['public_mp4'], 'public/' + video.media_asset.variants['mp4'])


class TransitionNotificationTests(UnboxTestCase):

    def setUp(self):
        super().setUp()
        self.author = make_user()
        self.admin = make_admin()
        self.other_admin = make_admin()
        self.inactive_admin = make_admin(is_active=False)
        self.pending_admin = make_admin(approval_status='pending')

    def run_transition(self, content, user, transition, reason=''):
        with self.captureOnCommitCallbacks(execute=True):
            perform_transition(content, user, transition, reason=reason)

    def kinds_for(self, user):
        return list(Notification.objects.filter(recipient=user).values_list('kind', flat=True))

    def test_publish_notifies_author(self):
        blog = make_blog(self.author, status='pending')
        self.run_transition(blog, self.admin, 'publish')
        self.assertEqual(self.kinds_for(self.author), [Kind.PUBLISHED])
        self.assertEqual(Notification.objects.count(), 1)

    def test_reject_notifies_author_with_reason(self):
        blog = make_blog(self.author, status='pending')
        self.run_transition(blog, self.admin, 'reject', reason='Needs a better photo.')
        notification = Notification.objects.get()
        self.assertEqual((notification.recipient, notification.kind, notification.message),
                         (self.author, Kind.REJECTED, 'Needs a better photo.'))

    def test_submit_notifies_active_approved_admins(self):
        blog = make_blog(self.author, status='draft')
        self.run_transition(blog, self.author, 'submit')
        recipients = set(Notification.objects.filter(kind=Kind.SUBMITTED).values_list('recipient', flat=True))
        self.assertEqual(recipients, {self.admin.pk, self.other_admin.pk})

    def test_no_notification_for_own_actions(self):
        blog = make_blog(self.admin, status='draft')
        self.run_transition(blog, self.admin, 'submit')
        self.assertEqual(self.kinds_for(self.admin), [])
        self.assertEqual(self.kinds_for(self.other_admin), [Kind.SUBMITTED])

        self.run_transition(blog, self.admin, 'publish')
        self.assertEqual(self.kinds_for(self.admin), [])

        own_pending = make_blog(self.admin, status='pending')
        self.run_transition(own_pending, self.admin, 'reject', reason='Changed my mind.')
        self.assertEqual(self.kinds_for(self.admin), [])

    def test_archive_restore_withdraw_send_nothing(self):
        blog = make_blog(self.author, status='published')
        self.run_transition(blog, self.admin, 'archive')
        self.run_transition(blog, self.admin, 'restore')
        pending = make_blog(self.author, status='pending')
        self.run_transition(pending, self.author, 'withdraw')
        self.assertEqual(Notification.objects.count(), 0)

    def test_nothing_is_sent_if_the_transition_fails(self):
        blog = make_blog(self.author, status='pending')
        with mock.patch.object(Blog, 'on_status_change', side_effect=ClientError({'Error': {}}, 'Op')), \
                self.assertLogs('apps.moderation.services', 'ERROR'):
            with self.captureOnCommitCallbacks(execute=True):
                with self.assertRaises(ValidationError):
                    perform_transition(blog, self.admin, 'publish')
        self.assertEqual(Notification.objects.count(), 0)
