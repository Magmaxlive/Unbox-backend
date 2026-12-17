"""
Step 7: "Request changes" (back to the author to fix and resubmit) versus a
final "Reject" (the author can read the reason and delete it, nothing more).
"""

import importlib

from django.apps import apps as django_apps
from django.core import mail
from django.urls import reverse

from apps.blogs.models import Blog
from apps.core.tests.helpers import UnboxAPITestCase, make_admin, make_blog, make_user, make_video, make_video_asset
from apps.media_assets.models import Media_asset
from apps.moderation.models import ContentActivity
from apps.notifications.models import Notification
from apps.revisions.models import Revision
from apps.videos.models import Video

Kind = Notification.Kind
Action = ContentActivity.Action


class RequestChangesTests(UnboxAPITestCase):

    def setUp(self):
        super().setUp()
        self.author = make_user()
        self.admin = make_admin()

    def act(self, item, action, user=None, reason='Add the location.'):
        self.login(user or self.admin)
        name = f'{item._meta.model_name}-{action}'
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(reverse(name, args=[item.pk]), {'reason': reason}, format='json')

    def test_request_changes_sends_it_back(self):
        video = make_video(self.author, status='pending', title='Lake Tekapo')
        mail.outbox.clear()
        response = self.act(video, 'request-changes', reason='  Add the location.  ')
        self.assertEqual(response.status_code, 200, response.data)

        video.refresh_from_db()
        self.assertEqual((video.status, video.rejection_reason, video.reviewed_by),
                         ('changes_requested', 'Add the location.', self.admin))
        self.assertTrue(ContentActivity.objects.filter(
            object_id=video.pk, action=Action.CHANGES_REQUESTED, to_status='changes_requested',
            note='Add the location.').exists())

        note = Notification.objects.get(recipient=self.author)
        self.assertEqual(note.kind, Kind.CHANGES_REQUESTED)
        self.assertEqual(note.title, 'Your video "Lake Tekapo" needs changes')
        self.assertEqual(note.message, 'Add the location.')
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('needs changes', mail.outbox[0].subject)

    def test_author_fixes_and_resubmits(self):
        blog = make_blog(self.author, status='pending')
        self.act(blog, 'request-changes')
        self.login(self.author)
        response = self.client.patch(reverse('blogs', args=[blog.pk]), {'title': 'Fixed'}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        response = self.client.post(reverse('blog-submit', args=[blog.pk]))
        self.assertEqual(response.status_code, 200, response.data)
        blog.refresh_from_db()
        self.assertEqual((blog.status, blog.rejection_reason), ('pending', ''))

    def test_both_need_a_reason(self):
        blog = make_blog(self.author, status='pending')
        for action, message in (('request-changes', 'Tell the author what needs to change.'),
                                ('reject', 'A reason is required when rejecting content.')):
            with self.subTest(action=action):
                response = self.act(blog, action, reason='   ')
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.data['reason'], message)
        blog.refresh_from_db()
        self.assertEqual(blog.status, 'pending')

    def test_only_admins_and_only_pending(self):
        blog = make_blog(self.author, status='pending')
        self.assertEqual(self.act(blog, 'request-changes', user=self.author).status_code, 403)
        published = make_blog(self.author, status='published')
        self.assertEqual(self.act(published, 'request-changes').status_code, 403)


class FinalRejectTests(UnboxAPITestCase):

    def setUp(self):
        super().setUp()
        self.author = make_user()
        self.admin = make_admin()
        self.blog = make_blog(self.author, status='pending', title='Kaikoura whales')
        mail.outbox.clear()
        self.login(self.admin)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(reverse('blog-reject', args=[self.blog.pk]),
                                        {'reason': 'Not about New Zealand.'}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.blog.refresh_from_db()

    def test_status_activity_and_notification(self):
        self.assertEqual((self.blog.status, self.blog.rejection_reason), ('rejected', 'Not about New Zealand.'))
        self.assertTrue(ContentActivity.objects.filter(
            object_id=self.blog.pk, action=Action.REJECTED, to_status='rejected').exists())

        note = Notification.objects.get(recipient=self.author)
        self.assertEqual(note.kind, Kind.REJECTED)
        self.assertEqual(note.title, 'Your blog "Kaikoura whales" wasn\'t accepted')
        self.assertEqual(note.message, 'Not about New Zealand.')
        self.assertEqual(len(mail.outbox), 1)

    def test_author_cannot_edit_or_resubmit(self):
        self.login(self.author)
        response = self.client.patch(reverse('blogs', args=[self.blog.pk]), {'title': 'Try again'}, format='json')
        self.assertEqual(response.status_code, 403)
        self.assertEqual(str(response.data['detail']), "Rejected content is final and can't be changed. You can still delete it.")

        response = self.client.post(reverse('blog-submit', args=[self.blog.pk]))
        self.assertEqual(response.status_code, 403)
        self.assertEqual(str(response.data['detail']), "Rejected content is final and can't be resubmitted.")

        # nor propose changes through a revision
        response = self.client.put(reverse('blog-revision', args=[self.blog.pk]), {'title': 'x'}, format='json')
        self.assertEqual(response.status_code, 403)

    def test_author_still_sees_the_reason_and_can_delete(self):
        self.login(self.author)
        response = self.client.get(reverse('blogs', args=[self.blog.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual((response.data['status'], response.data['rejection_reason']),
                         ('rejected', 'Not about New Zealand.'))
        self.assertEqual(self.client.delete(reverse('blogs', args=[self.blog.pk])).status_code, 204)

    def test_admins_can_delete_but_not_publish_or_edit(self):
        other_admin = make_admin()
        self.login(other_admin)
        self.assertEqual(self.client.post(reverse('blog-publish', args=[self.blog.pk])).status_code, 403)
        response = self.client.patch(reverse('blogs', args=[self.blog.pk]), {'title': 'x'}, format='json')
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.client.delete(reverse('blogs', args=[self.blog.pk])).status_code, 204)


class StatusListsTests(UnboxAPITestCase):
    """Filters, the review queue and the dashboard summary know both statuses."""

    def setUp(self):
        super().setUp()
        self.author = make_user()
        self.admin = make_admin()
        self.sent_back = make_blog(self.author, status='changes_requested', rejection_reason='Add sources.')
        self.rejected = make_blog(self.author, status='rejected', rejection_reason='Off topic.')

    def test_status_in_filter(self):
        self.login(self.author)
        response = self.client.get(reverse('blogs'), {'status_in': 'changes_requested'})
        self.assertEqual([row['id'] for row in response.data['results']], [str(self.sent_back.pk)])
        response = self.client.get(reverse('blogs'), {'status_in': 'changes_requested,rejected'})
        self.assertEqual(response.data['count'], 2)

    def test_neither_is_in_the_review_queue(self):
        self.login(self.admin)
        response = self.client.get(reverse('review-queue'))
        self.assertEqual(response.data['counts']['total'], 0)

    def test_dashboard_counts_and_attention(self):
        failed_video = make_video(
            self.author, status='changes_requested', source_type='upload', complete=False,
            media_asset=make_video_asset(self.author, status=Media_asset.Status.FAILED, failure_reason='Bad file.'),
        )
        self.login(self.author)
        data = self.client.get(reverse('dashboard-summary')).data
        self.assertEqual(data['counts']['blogs']['changes_requested'], 1)
        self.assertEqual(data['counts']['blogs']['rejected'], 1)
        self.assertEqual(data['counts']['blogs']['total'], 2)
        self.assertEqual(data['counts']['videos']['changes_requested'], 1)

        # sent back: something to do; a final rejection: nothing to do
        issues = {(entry['id'], entry['issue']) for entry in data['attention']}
        self.assertIn((str(self.sent_back.pk), 'changes_requested'), issues)
        self.assertNotIn(str(self.rejected.pk), {entry['id'] for entry in data['attention']})
        self.assertIn(str(failed_video.pk), {entry['id'] for entry in data['attention']})


class DataMigrationTests(UnboxAPITestCase):
    """Existing "rejected" (the old send-back) becomes changes_requested."""

    def migration(self, app, name):
        return importlib.import_module(f'apps.{app}.migrations.{name}')

    def test_items_activities_and_open_revisions_are_converted(self):
        author = make_user()
        blog = make_blog(author, status='published')
        Blog.objects.filter(pk=blog.pk).update(status='rejected')
        video = make_video(author, status='published')
        Video.objects.filter(pk=video.pk).update(status='rejected')
        revision = Revision.objects.create(blog=make_blog(author, status='published'), author=author, status='rejected')
        activity = ContentActivity.record(blog, author, 'rejected', from_status='pending', to_status='rejected', note='x')
        revision_activity = ContentActivity.record(blog, author, 'revision_rejected', note='y')

        self.migration('blogs', '0005_changes_requested').forwards(django_apps, None)
        self.migration('videos', '0006_changes_requested').forwards(django_apps, None)
        self.migration('revisions', '0003_open_rejected_to_changes_requested').forwards(django_apps, None)
        self.migration('moderation', '0004_changes_requested').forwards(django_apps, None)

        for obj in (blog, video, revision, activity, revision_activity):
            obj.refresh_from_db()
        self.assertEqual((blog.status, video.status, revision.status),
                         ('changes_requested', 'changes_requested', 'changes_requested'))
        self.assertEqual((activity.action, activity.to_status), ('changes_requested', 'changes_requested'))
        self.assertEqual(revision_activity.action, 'revision_changes_requested')

        # and back
        self.migration('blogs', '0005_changes_requested').backwards(django_apps, None)
        self.migration('moderation', '0004_changes_requested').backwards(django_apps, None)
        blog.refresh_from_db()
        activity.refresh_from_db()
        self.assertEqual((blog.status, activity.action), ('rejected', 'rejected'))
