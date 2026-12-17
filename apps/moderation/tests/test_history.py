"""
Approval history: every step of an item's (and a revision's) life is logged,
and the timeline merges it with the comments for whoever may see them.
"""

import importlib
from datetime import timedelta
from unittest import mock

from django.apps import apps as django_apps
from django.urls import reverse
from django.utils import timezone

from apps.blogs.models import Blog
from apps.core.tests.helpers import UnboxAPITestCase, make_admin, make_blog, make_category, make_image, make_user
from apps.moderation.models import ContentActivity
from apps.revisions.models import Revision

Action = ContentActivity.Action


class HistoryTestCase(UnboxAPITestCase):

    def setUp(self):
        super().setUp()
        self.author = make_user(name='Aroha')
        self.admin = make_admin(name='Mere')
        self.revalidate = mock.patch('apps.public.signals.revalidate_public_site').start()
        self.addCleanup(mock.patch.stopall)

    def as_user(self, user):
        self.login(user)
        return self

    def call(self, method, name, *args, data=None):
        with self.captureOnCommitCallbacks(execute=True):
            response = getattr(self.client, method)(reverse(name, args=args), data or {}, format='json')
        self.assertLess(response.status_code, 300, getattr(response, 'data', None))
        return response

    def history(self, user, name, pk, **params):
        self.login(user)
        response = self.client.get(reverse(name, args=[pk]), params)
        self.assertEqual(response.status_code, 200, response.data)
        return response.data

    def actions(self, data):
        return [entry['action'] for entry in data['results']]


class ItemLifecycleTests(HistoryTestCase):

    def test_every_step_is_in_the_history(self):
        self.as_user(self.author)
        blog_id = self.call('post', 'blogs', data={'title': 'Kaikoura whales', 'content': '<p>Whales.</p>'}).data['id']
        Blog.objects.filter(pk=blog_id).update(
            category=make_category(), cover_image=make_image(self.author), content='<p>Whales.</p>', excerpt='Whales.',
        )

        self.call('post', 'blog-submit', blog_id)
        self.call('patch', 'blogs', blog_id, data={'title': 'Kaikoura whale watching'})   # edited in review
        self.as_user(self.admin).call('post', 'blog-request-changes', blog_id, data={'reason': 'Add the season.'})
        self.call('post', 'blog-comments', blog_id, data={'body': 'Spring is best.'})
        self.call('post', 'blog-comments', blog_id, data={'body': 'Mere, check the photo rights.', 'internal': True})
        self.as_user(self.author).call('post', 'blog-comments', blog_id, data={'body': 'Added it.'})
        self.call('post', 'blog-submit', blog_id)
        self.as_user(self.admin).call('post', 'blog-publish', blog_id)
        self.call('post', 'blog-archive', blog_id)
        self.call('post', 'blog-restore', blog_id)

        admin_view = self.history(self.admin, 'blog-history', blog_id)
        expected_oldest_first = [
            'created', 'submitted', 'edited', 'changes_requested',
            'comment', 'comment', 'comment',
            'submitted', 'published', 'archived', 'restored',
        ]
        self.assertEqual(admin_view['count'], len(expected_oldest_first))
        self.assertEqual(self.actions(admin_view), list(reversed(expected_oldest_first)))   # newest first

        entries = {entry['label']: entry for entry in admin_view['results']}
        sent_back = entries['Changes requested']
        self.assertEqual((sent_back['note'], sent_back['actor_name'], sent_back['actor_role']),
                         ('Add the season.', 'Mere', 'admin'))
        self.assertEqual(entries['Edited']['note'], 'Edited after submission.')
        self.assertEqual(entries['Edited']['changed_fields'], ['title'])
        self.assertTrue(entries['Internal note']['internal'])

        # the author sees everything except the internal note
        author_view = self.history(self.author, 'blog-history', blog_id)
        self.assertEqual(author_view['count'], len(expected_oldest_first) - 1)
        self.assertNotIn('Mere, check the photo rights.', [entry['note'] for entry in author_view['results']])

    def test_final_rejection_shows_the_reason(self):
        blog = make_blog(self.author, status='pending')
        self.as_user(self.admin).call('post', 'blog-reject', blog.pk, data={'reason': "Not about New Zealand."})
        [entry] = self.history(self.author, 'blog-history', blog.pk)['results']
        self.assertEqual((entry['action'], entry['label'], entry['note']), ('rejected', 'Rejected', 'Not about New Zealand.'))

    def test_image_removed_is_logged(self):
        image = make_image(self.author)
        blog = make_blog(self.author, status='published', cover_image=image)
        with mock.patch('apps.media_assets.storage.delete_objects'), mock.patch('apps.media_assets.storage.invalidate_cdn'):
            self.as_user(self.author).call('delete', 'media-detail', image.pk)
        [entry] = self.history(self.author, 'blog-history', blog.pk)['results']
        self.assertEqual((entry['action'], entry['changed_fields']), ('image_removed', ['cover_image']))

    def test_paged(self):
        blog = make_blog(self.author, status='pending')
        for n in range(5):
            ContentActivity.record(blog, self.author, Action.EDITED, note=f'Edit {n}')
        data = self.history(self.admin, 'blog-history', blog.pk, page_size=2)
        self.assertEqual((data['count'], len(data['results'])), (5, 2))
        self.assertIsNotNone(data['next'])

    def test_who_can_see_it(self):
        blog = make_blog(self.author, status='pending')
        self.login(make_user())
        self.assertEqual(self.client.get(reverse('blog-history', args=[blog.pk])).status_code, 404)
        draft = make_blog(self.author, status='draft')
        self.login(self.admin)
        self.assertEqual(self.client.get(reverse('blog-history', args=[draft.pk])).status_code, 404)
        self.client.logout()
        self.assertEqual(self.client.get(reverse('blog-history', args=[blog.pk])).status_code, 401)


class RevisionHistoryTests(HistoryTestCase):

    def setUp(self):
        super().setUp()
        self.blog = make_blog(self.author, status='published', title='Lake Tekapo')
        self.as_user(self.author).call('put', 'blog-revision', self.blog.pk, data={'title': 'Lake Tekapo at night'})
        self.revision = Revision.objects.get()

    def test_revision_events_and_comments(self):
        self.call('post', 'blog-revision-submit', self.blog.pk)
        self.as_user(self.admin).call('post', 'blog-revision-request-changes', self.blog.pk, data={'reason': 'Name the stars.'})
        self.call('post', 'revision-comments', self.revision.pk, data={'body': 'Southern Cross?'})
        self.as_user(self.author).call('put', 'blog-revision', self.blog.pk, data={'title': 'Stars over Lake Tekapo'})
        self.call('post', 'blog-revision-submit', self.blog.pk)
        self.as_user(self.admin).call('post', 'blog-revision-approve', self.blog.pk)

        data = self.history(self.author, 'revision-history', self.revision.pk)
        self.assertEqual(self.actions(data), [
            'revision_approved', 'revision_submitted', 'comment', 'revision_changes_requested', 'revision_submitted',
        ])
        self.assertTrue(all(entry['revision'] == str(self.revision.pk) for entry in data['results']))
        self.assertEqual(data['results'][3]['note'], 'Name the stars.')

        # the item's history has the revision events (not the revision's comments)
        item_actions = self.actions(self.history(self.admin, 'blog-history', self.blog.pk))
        self.assertIn('revision_approved', item_actions)
        self.assertNotIn('comment', item_actions)

    def test_a_new_revision_has_its_own_history(self):
        self.call('delete', 'blog-revision', self.blog.pk)   # discarded
        self.call('put', 'blog-revision', self.blog.pk, data={'title': 'Another idea'})
        second = Revision.objects.exclude(pk=self.revision.pk).get()
        self.assertEqual(self.actions(self.history(self.author, 'revision-history', self.revision.pk)),
                         ['revision_discarded'])
        self.assertEqual(self.history(self.author, 'revision-history', second.pk)['count'], 0)

    def test_proposed_image_deleted_is_logged_on_the_revision(self):
        image = make_image(self.author)
        Revision.objects.filter(pk=self.revision.pk).update(image=image, changed_fields=['title', 'cover_image'])
        with mock.patch('apps.media_assets.storage.delete_objects'), mock.patch('apps.media_assets.storage.invalidate_cdn'):
            self.call('delete', 'media-detail', image.pk)
        [entry] = self.history(self.author, 'revision-history', self.revision.pk)['results']
        self.assertEqual(entry['action'], 'image_removed')
        self.assertIn('proposed image', entry['note'])

    def test_admins_cannot_see_a_draft_revision(self):
        self.login(self.admin)
        self.assertEqual(self.client.get(reverse('revision-history', args=[self.revision.pk])).status_code, 404)


class LinkPastRevisionEventsTests(HistoryTestCase):
    """The data migration that links events logged before the revision field existed."""

    def link(self):
        importlib.import_module('apps.moderation.migrations.0006_link_past_revision_events').link(django_apps, None)

    def test_events_go_to_the_revision_open_at_the_time(self):
        blog = make_blog(self.author, status='published')
        now = timezone.now()
        old = Revision.objects.create(blog=blog, author=self.author, status='approved', reviewed_at=now - timedelta(days=5))
        Revision.objects.filter(pk=old.pk).update(created_at=now - timedelta(days=6))
        current = Revision.objects.create(blog=blog, author=self.author, status='pending')
        Revision.objects.filter(pk=current.pk).update(created_at=now - timedelta(days=1))

        def event(action, days_ago):
            activity = ContentActivity.record(blog, self.author, action)
            ContentActivity.objects.filter(pk=activity.pk).update(created_at=now - timedelta(days=days_ago))
            return activity

        old_event = event(Action.REVISION_SUBMITTED, 5.5)
        current_event = event(Action.REVISION_SUBMITTED, 0.5)
        between = event(Action.REVISION_SUBMITTED, 3)          # matches neither
        not_a_revision_event = event(Action.EDITED, 0.5)

        self.link()
        for activity in (old_event, current_event, between, not_a_revision_event):
            activity.refresh_from_db()
        self.assertEqual(old_event.revision_id, old.pk)
        self.assertEqual(current_event.revision_id, current.pk)
        self.assertIsNone(between.revision_id)
        self.assertIsNone(not_a_revision_event.revision_id)
