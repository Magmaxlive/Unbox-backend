"""Bulk archive / restore / delete / change category."""

import uuid
from unittest import mock

from django.urls import reverse

from apps.blogs.models import Blog
from apps.core.tests.helpers import UnboxAPITestCase, make_admin, make_blog, make_category, make_user, make_video
from apps.media_assets.transcoding import output_prefix
from apps.moderation.models import ContentActivity


class BulkTests(UnboxAPITestCase):

    def setUp(self):
        super().setUp()
        self.author = make_user()
        self.admin = make_admin()
        self.login(self.admin)

    def post(self, name, ids, **extra):
        return self.client.post(reverse(name), {'ids': [str(i) for i in ids], **extra}, format='json')

    def test_at_most_50_ids(self):
        too_many = [uuid.uuid4() for _ in range(51)]
        for name in ('blog-bulk-archive', 'blog-bulk-restore', 'blog-bulk-delete', 'video-bulk-archive'):
            with self.subTest(name=name):
                response = self.post(name, too_many)
                self.assertEqual(response.status_code, 400)
                self.assertIn('ids', response.data)

        response = self.post('blog-bulk-archive', too_many[:50])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data['skipped']), 50)

    def test_empty_or_invalid_ids(self):
        self.assertEqual(self.post('blog-bulk-archive', []).status_code, 400)
        self.assertEqual(self.post('blog-bulk-archive', ['not-a-uuid']).status_code, 400)

    def test_archive_partial_results(self):
        published = make_blog(self.author, status='published')
        published_2 = make_blog(self.author, status='published')
        pending = make_blog(self.author, status='pending')
        others_draft = make_blog(self.author, status='draft')
        missing = uuid.uuid4()

        ids = [published.pk, pending.pk, others_draft.pk, missing, published_2.pk, published.pk]
        response = self.post('blog-bulk-archive', ids)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['succeeded'], [str(published.pk), str(published_2.pk)])  # duplicate dropped
        skipped = {item['id']: item for item in response.data['skipped']}
        self.assertEqual(set(skipped), {str(pending.pk), str(others_draft.pk), str(missing)})
        self.assertEqual(skipped[str(others_draft.pk)], {'id': str(others_draft.pk), 'title': '', 'reason': 'Not found.'})
        self.assertEqual(skipped[str(pending.pk)]['title'], pending.title)
        self.assertTrue(skipped[str(pending.pk)]['reason'])

        statuses = dict(Blog.objects.values_list('pk', 'status'))
        self.assertEqual((statuses[published.pk], statuses[pending.pk]), ('archived', 'pending'))
        self.assertEqual(ContentActivity.objects.filter(action='archived').count(), 2)

    def test_restore(self):
        archived = make_blog(self.author, status='archived')
        published = make_blog(self.author, status='published')
        response = self.post('blog-bulk-restore', [archived.pk, published.pk])
        self.assertEqual(response.data['succeeded'], [str(archived.pk)])
        self.assertEqual([item['id'] for item in response.data['skipped']], [str(published.pk)])

    def test_archive_and_restore_are_admin_only(self):
        own = make_blog(self.author, status='published')
        self.login(self.author)
        for name in ('blog-bulk-archive', 'blog-bulk-restore', 'video-bulk-archive', 'video-bulk-restore'):
            with self.subTest(name=name):
                self.assertEqual(self.post(name, [own.pk]).status_code, 403)
        own.refresh_from_db()
        self.assertEqual(own.status, 'published')

    def test_anonymous_refused(self):
        self.client.cookies.clear()
        self.assertEqual(self.post('blog-bulk-archive', [uuid.uuid4()]).status_code, 401)

    def test_video_archive_invalidates_cdn_once(self):
        videos = [make_video(self.author, status='published', source_type='upload') for _ in range(2)]
        with mock.patch('apps.media_assets.storage.delete_objects') as delete, \
                mock.patch('apps.media_assets.storage.invalidate_cdn') as invalidate:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.post('video-bulk-archive', [v.pk for v in videos])
        self.assertEqual(len(response.data['succeeded']), 2)
        self.assertEqual(delete.call_count, 2)
        invalidate.assert_called_once()
        [paths] = invalidate.call_args.args
        expected = [f'public/{output_prefix(v.media_asset)}*' for v in videos]
        self.assertEqual(sorted(paths), sorted(expected))

    def test_delete_partial_results(self):
        rejected = make_blog(self.author, status='rejected')
        archived = make_blog(self.author, status='archived')
        published = make_blog(self.author, status='published')
        response = self.post('blog-bulk-delete', [rejected.pk, archived.pk, published.pk])
        self.assertEqual(response.data['succeeded'], [str(rejected.pk), str(archived.pk)])
        self.assertEqual([item['id'] for item in response.data['skipped']], [str(published.pk)])
        self.assertEqual(list(Blog.objects.values_list('pk', flat=True)), [published.pk])

    def test_contributor_bulk_delete_uses_their_own_rules(self):
        own_draft = make_blog(self.author, status='draft')
        own_published = make_blog(self.author, status='published')
        someone_else = make_blog(make_user(), status='rejected')
        self.login(self.author)
        response = self.post('blog-bulk-delete', [own_draft.pk, own_published.pk, someone_else.pk])
        self.assertEqual(response.data['succeeded'], [str(own_draft.pk)])
        reasons = {item['id']: item['reason'] for item in response.data['skipped']}
        self.assertEqual(reasons[str(someone_else.pk)], 'Not found.')
        self.assertIn(str(own_published.pk), reasons)

    def test_change_category_partial_results(self):
        target = make_category()
        pending = make_blog(self.author, status='pending')
        already = make_blog(self.author, status='published', category=target)
        rejected = make_blog(self.author, status='rejected')  # back with its author
        response = self.post('blog-bulk-category', [pending.pk, already.pk, rejected.pk], category=str(target.pk))
        self.assertEqual(response.data['succeeded'], [str(pending.pk)])
        reasons = {item['id']: item['reason'] for item in response.data['skipped']}
        self.assertEqual(reasons[str(already.pk)], 'Already in this category.')
        self.assertIn(str(rejected.pk), reasons)
        pending.refresh_from_db()
        self.assertEqual(pending.category, target)

    def test_change_category_needs_active_category(self):
        inactive = make_category(is_active=False)
        blog = make_blog(self.author, status='pending')
        response = self.post('blog-bulk-category', [blog.pk], category=str(inactive.pk))
        self.assertEqual(response.status_code, 400)
        self.assertIn('category', response.data)
