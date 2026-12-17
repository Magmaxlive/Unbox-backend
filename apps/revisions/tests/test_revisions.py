"""
Revisions: a contributor's changes to their own published or archived item,
live only once an admin approves them. S3, MediaConvert, CloudFront, the
embed check and the public site refresh are mocked.
"""

from unittest import mock

from django.core import mail
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.urls import reverse

from apps.core.tests.helpers import (
    UnboxAPITestCase, make_admin, make_blog, make_category, make_image, make_user, make_video,
    make_video_asset,
)
from apps.media_assets.models import Media_asset
from apps.moderation.models import ContentActivity
from apps.notifications.models import Notification
from apps.revisions.models import Revision
from apps.videos.embeds import EmbedError, ParsedEmbed
from apps.videos.tests.test_replacements import ReplacementTestCase

Action = ContentActivity.Action
NEW_URL = 'https://vimeo.com/123456789'


class RevisionTestCase(UnboxAPITestCase):

    def setUp(self):
        super().setUp()
        self.author = make_user()
        self.other = make_user()
        self.admin = make_admin()
        self.revalidate = self.patch('apps.public.signals.revalidate_public_site')
        self.patch('apps.media_assets.storage.presign_get').return_value = 'https://signed.example.test/x'

    def patch(self, target, **kwargs):
        patcher = mock.patch(target, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    # requests

    def url(self, item, action=None):
        kind = item._meta.model_name
        name = f'{kind}-revision' + (f'-{action}' if action else '')
        return reverse(name, args=[item.pk])

    def put(self, item, data, user=None):
        self.login(user or self.author)
        return self.client.put(self.url(item), data, format='json')

    def act(self, item, action, user=None, data=None):
        self.login(user or self.author)
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(self.url(item, action), data or {}, format='json')

    def submitted(self, item, data=None):
        """An item with a submitted revision."""
        response = self.put(item, data or {'title': 'A better title'})
        self.assertIn(response.status_code, (200, 201), response.data)
        response = self.act(item, 'submit')
        self.assertEqual(response.status_code, 200, response.data)
        return Revision.objects.get(pk=response.data['id'])

    def item_detail(self, item, user):
        self.login(user)
        name = 'blogs' if item._meta.model_name == 'blog' else 'video-detail'
        return self.client.get(reverse(name, args=[item.pk])).data


class SaveRevisionTests(RevisionTestCase):

    def test_first_save_creates_a_draft_and_the_live_item_is_untouched(self):
        blog = make_blog(self.author, status='published')
        self.revalidate.reset_mock()
        response = self.put(blog, {'title': 'New title', 'content': '<p>New words.</p><script>x</script>'})
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['status'], 'draft')
        self.assertEqual(response.data['values']['title'], 'New title')
        self.assertEqual(response.data['values']['content'], '<p>New words.</p>')   # sanitised
        self.assertEqual(sorted(response.data['changed_fields']), ['content', 'title'])
        self.assertEqual([d['field'] for d in response.data['diff']], ['title', 'content'])

        blog.refresh_from_db()
        self.assertTrue(blog.title.startswith('Blog '))
        self.revalidate.assert_not_called()

        # second save updates the same revision
        again = self.put(blog, {'excerpt': 'Shorter.'})
        self.assertEqual(again.status_code, 200)
        self.assertEqual(again.data['id'], response.data['id'])
        self.assertEqual(Revision.objects.count(), 1)

    def test_setting_a_field_back_to_the_live_value_is_not_a_change(self):
        blog = make_blog(self.author, status='published')
        self.put(blog, {'title': 'New title'})
        response = self.put(blog, {'title': blog.title})
        self.assertEqual(response.data['changed_fields'], [])

    def test_only_published_or_archived_items(self):
        for status in ('draft', 'pending', 'changes_requested', 'rejected'):
            with self.subTest(status=status):
                blog = make_blog(self.author, status=status)
                response = self.put(blog, {'title': 'x'})
                self.assertEqual(response.status_code, 403)
                self.assertIn('Edit it directly', response.data['detail'])
        for status in ('published', 'archived'):
            with self.subTest(status=status):
                self.assertEqual(self.put(make_blog(self.author, status=status), {'title': 'x'}).status_code, 201)

    def test_only_the_author_and_not_admins(self):
        video = make_video(self.author, status='published')
        self.assertEqual(self.put(video, {'title': 'x'}, user=self.other).status_code, 404)   # not visible
        response = self.put(video, {'title': 'x'}, user=self.admin)
        self.assertEqual(response.status_code, 403)

        # an admin's own published item: they edit it directly
        own = make_video(self.admin, status='published')
        self.assertEqual(self.put(own, {'title': 'x'}, user=self.admin).status_code, 403)
        self.assertFalse(Revision.objects.exists())

    def test_admins_still_edit_live_items_directly(self):
        blog = make_blog(self.author, status='published')
        self.login(self.admin)
        response = self.client.patch(reverse('blogs', args=[blog.pk]), {'title': 'Admin title'}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        blog.refresh_from_db()
        self.assertEqual(blog.title, 'Admin title')

    def test_image_and_category_are_checked_like_the_live_form(self):
        blog = make_blog(self.author, status='published')
        not_mine = make_image(self.other)
        response = self.put(blog, {'cover_image': str(not_mine.pk)})
        self.assertEqual(response.status_code, 400)
        self.assertIn('cover_image', response.data)

        mine = make_image(self.author)
        category = make_category()
        response = self.put(blog, {'cover_image': str(mine.pk), 'category': str(category.pk)})
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['values']['cover_image_detail']['id'], str(mine.pk))
        diff = {d['field']: d for d in response.data['diff']}
        self.assertEqual(diff['category']['new']['id'], str(category.pk))
        self.assertIn('url', diff['cover_image']['new'])

    def test_empty_blog_content_is_refused(self):
        blog = make_blog(self.author, status='published')
        response = self.put(blog, {'content': '<p> </p>'})
        self.assertEqual(response.status_code, 400)
        self.assertIn('content', response.data)


class EmbedLinkTests(RevisionTestCase):

    def test_a_new_link_is_checked_and_stored_canonical(self):
        verify = self.patch('apps.revisions.serializers.verify_embed')
        video = make_video(self.author, status='published')
        response = self.put(video, {'source_url': NEW_URL + '?share=1'})
        self.assertEqual(response.status_code, 201, response.data)
        verify.assert_called_once_with(ParsedEmbed('vimeo', '123456789', NEW_URL))
        self.assertEqual(response.data['values']['source_url'], NEW_URL)
        self.assertEqual(response.data['values']['provider'], 'vimeo')
        diff = {d['field']: d for d in response.data['diff']}
        self.assertEqual(diff['source_url']['old']['url'], video.source_url)
        self.assertIn('player.vimeo.com', diff['source_url']['new']['player_url'])

        video.refresh_from_db()
        self.assertEqual(video.provider, 'youtube')

    def test_a_link_that_fails_the_check_is_refused(self):
        self.patch('apps.revisions.serializers.verify_embed', side_effect=EmbedError('This video is private.'))
        response = self.put(make_video(self.author, status='published'), {'source_url': NEW_URL})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['source_url'], ['This video is private.'])

    def test_the_same_link_is_not_checked_again_and_it_cannot_be_removed(self):
        verify = self.patch('apps.revisions.serializers.verify_embed')
        video = make_video(self.author, status='published')
        self.assertEqual(self.put(video, {'source_url': video.source_url}).status_code, 201)
        verify.assert_not_called()
        self.assertEqual(self.put(video, {'source_url': ''}).status_code, 400)

    def test_setting_the_live_link_again_drops_the_proposal(self):
        verify = self.patch('apps.revisions.serializers.verify_embed')
        video = make_video(self.author, status='published')
        self.put(video, {'source_url': NEW_URL, 'title': 'New'})
        response = self.put(video, {'source_url': video.source_url})
        self.assertEqual(response.data['changed_fields'], ['title'])
        self.assertEqual(response.data['values']['provider'], 'youtube')
        self.assertEqual(verify.call_count, 1)

    def test_uploaded_videos_take_no_link(self):
        video = make_video(self.author, status='published', source_type='upload')
        self.patch('apps.media_assets.storage.copy_object')
        response = self.put(video, {'source_url': NEW_URL})
        self.assertEqual(response.status_code, 400)
        self.assertIn('source_url', response.data)


class OneOpenRevisionTests(RevisionTestCase):

    def test_the_database_allows_one_open_revision_per_item(self):
        blog = make_blog(self.author, status='published')
        Revision.objects.create(blog=blog, author=self.author, status='pending')
        for status in ('draft', 'pending', 'changes_requested'):
            with self.subTest(status=status), self.assertRaises(IntegrityError), transaction.atomic():
                Revision.objects.create(blog=blog, author=self.author, status=status)

    def test_closed_revisions_do_not_count(self):
        video = make_video(self.author, status='published')
        Revision.objects.create(video=video, author=self.author, status='approved')
        Revision.objects.create(video=video, author=self.author, status='withdrawn')
        Revision.objects.create(video=video, author=self.author, status='draft')
        # another item is separate
        Revision.objects.create(video=make_video(self.author, status='published'), author=self.author)
        self.assertEqual(Revision.objects.count(), 4)

    def test_a_revision_belongs_to_exactly_one_item(self):
        for items in ({}, {'blog': make_blog(self.author), 'video': make_video(self.author)}):
            with self.subTest(items=list(items)), self.assertRaises(IntegrityError), transaction.atomic():
                Revision.objects.create(author=self.author, **items)

    def test_a_new_revision_can_start_after_one_closes(self):
        blog = make_blog(self.author, status='published')
        first = self.submitted(blog)
        self.act(blog, 'approve', user=self.admin)
        response = self.put(blog, {'title': 'Again'})
        self.assertEqual(response.status_code, 201)
        self.assertNotEqual(response.data['id'], str(first.pk))


class VisibilityTests(RevisionTestCase):

    def test_drafts_are_private_to_the_author(self):
        blog = make_blog(self.author, status='published')
        self.put(blog, {'title': 'New title'})

        self.login(self.author)
        self.assertEqual(self.client.get(self.url(blog)).status_code, 200)
        self.login(self.admin)
        self.assertEqual(self.client.get(self.url(blog)).status_code, 404)
        self.assertIsNone(self.item_detail(blog, self.admin)['open_revision'])

        summary = self.item_detail(blog, self.author)['open_revision']
        self.assertEqual(summary['status'], 'draft')

    def test_admins_see_it_once_submitted(self):
        video = make_video(self.author, status='published')
        revision = self.submitted(video)
        self.login(self.admin)
        response = self.client.get(self.url(video))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['author_name'], self.author.name)
        self.assertEqual(self.item_detail(video, self.admin)['open_revision']['id'], str(revision.pk))

        by_id = self.client.get(reverse('revision-detail', args=[revision.pk]))
        self.assertEqual(by_id.status_code, 200)
        self.login(self.other)
        self.assertEqual(self.client.get(reverse('revision-detail', args=[revision.pk])).status_code, 404)

    def test_item_lists_include_open_revision(self):
        blog = make_blog(self.author, status='published')
        self.put(blog, {'title': 'New title'})
        self.login(self.author)
        results = self.client.get(reverse('blogs')).data['results']
        self.assertEqual(results[0]['open_revision']['status'], 'draft')

    def test_no_open_revision(self):
        blog = make_blog(self.author, status='published')
        self.assertIsNone(self.item_detail(blog, self.author)['open_revision'])
        self.login(self.author)
        self.assertEqual(self.client.get(self.url(blog)).status_code, 404)

    def test_public_api_does_not_expose_revisions(self):
        blog = make_blog(self.author, status='published')
        self.put(blog, {'title': 'Secret new title'})
        self.client.logout()
        response = self.client.get(reverse('public-blog-detail', args=[blog.slug]))
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('open_revision', response.data)
        self.assertNotIn('Secret', str(response.data))


class SubmitTests(RevisionTestCase):

    def test_submit_notifies_admins_and_logs(self):
        blog = make_blog(self.author, status='published')
        revision = self.submitted(blog)
        self.assertEqual(revision.status, 'pending')
        self.assertIsNotNone(revision.submitted_at)

        note = Notification.objects.get(recipient=self.admin)
        self.assertEqual(note.kind, Notification.Kind.SUBMITTED)
        self.assertIn(blog.title, note.title)
        self.assertEqual(note.link, f'/admin/review?view=revision:{revision.pk}')
        self.assertFalse(Notification.objects.filter(recipient=self.author).exists())

        activity = ContentActivity.objects.get(object_id=blog.pk, action=Action.REVISION_SUBMITTED)
        self.assertEqual((activity.from_status, activity.to_status), ('published', 'published'))
        self.assertEqual(activity.changed_fields, ['title'])

    def test_nothing_to_submit(self):
        blog = make_blog(self.author, status='published')
        self.put(blog, {'title': blog.title})
        response = self.act(blog, 'submit')
        self.assertEqual(response.status_code, 400)
        self.assertIn('no changes', response.data['detail'])

    def test_checks_run_on_the_merged_result(self):
        # removing the thumbnail would leave the live video incomplete
        video = make_video(self.author, status='published')
        self.put(video, {'thumbnail': None, 'title': 'New'})
        response = self.act(video, 'submit')
        self.assertEqual(response.status_code, 400)
        self.assertIn('thumbnail', response.data)

        # unchanged live values count: a complete video with only a title change passes
        self.put(video, {'thumbnail': str(video.thumbnail_id)})
        self.assertEqual(self.act(video, 'submit').status_code, 200)

    def test_the_merged_check_uses_live_values_that_are_missing(self):
        # live item lost its image (step 2); the revision didn't propose one
        blog = make_blog(self.author, status='published')
        self.put(blog, {'title': 'New'})
        blog.cover_image = None
        blog.save()
        response = self.act(blog, 'submit')
        self.assertEqual(response.status_code, 400)
        self.assertIn('cover_image', response.data)

    def test_only_the_author_submits(self):
        blog = make_blog(self.author, status='published')
        self.put(blog, {'title': 'New'})
        Revision.objects.update(status='pending')
        self.assertEqual(self.act(blog, 'submit').status_code, 400)   # already in review

    def test_edit_in_review_is_marked(self):
        blog = make_blog(self.author, status='published')
        self.submitted(blog)
        response = self.put(blog, {'title': 'Even better'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['status'], 'pending')
        self.assertIsNotNone(response.data['edited_after_submission_at'])
        self.assertTrue(ContentActivity.objects.filter(object_id=blog.pk, action=Action.REVISION_EDITED).exists())

    def test_saving_the_same_values_in_review_is_not_an_edit(self):
        blog = make_blog(self.author, status='published')
        self.submitted(blog, {'title': 'A better title'})
        response = self.put(blog, {'title': 'A better title'})
        self.assertIsNone(response.data['edited_after_submission_at'])

    def test_draft_edits_are_not_marked(self):
        blog = make_blog(self.author, status='published')
        self.put(blog, {'title': 'One'})
        self.assertIsNone(self.put(blog, {'title': 'Two'}).data['edited_after_submission_at'])

    def test_resubmitting_clears_the_marker(self):
        blog = make_blog(self.author, status='published')
        self.submitted(blog)
        self.put(blog, {'title': 'Edited'})
        self.act(blog, 'request-changes', user=self.admin, data={'reason': 'Fix the spelling.'})
        response = self.act(blog, 'submit')
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.data['edited_after_submission_at'])
        self.assertEqual(response.data['rejection_reason'], '')


class ApproveTests(RevisionTestCase):

    def test_approve_applies_changes_and_keeps_status(self):
        for status in ('published', 'archived'):
            with self.subTest(status=status):
                blog = make_blog(self.author, status=status)
                category = make_category()
                self.submitted(blog, {'title': 'Approved title', 'category': str(category.pk)})
                self.revalidate.reset_mock()

                response = self.act(blog, 'approve', user=self.admin)
                self.assertEqual(response.status_code, 200, response.data)
                self.assertEqual(response.data['status'], 'approved')
                self.assertEqual(response.data['reviewed_by'], self.admin.pk)

                blog.refresh_from_db()
                self.assertEqual((blog.title, blog.category, blog.status), ('Approved title', category, status))
                if status == 'published':
                    self.revalidate.assert_called()   # saved with save(), so the public site refreshes
                self.assertIsNone(self.item_detail(blog, self.author)['open_revision'])

    def test_untouched_fields_show_the_live_value(self):
        blog = make_blog(self.author, status='published')
        self.put(blog, {'title': 'Author title'})
        blog.excerpt = 'Admin excerpt.'
        blog.save()
        self.login(self.author)
        data = self.client.get(self.url(blog)).data
        self.assertEqual(data['values']['excerpt'], 'Admin excerpt.')
        self.assertEqual(data['changed_fields'], ['title'])

    def test_approve_only_changes_the_proposed_fields(self):
        blog = make_blog(self.author, status='published')
        self.submitted(blog, {'title': 'Author title'})
        # meanwhile an admin edits another field directly
        blog.excerpt = 'Admin excerpt.'
        blog.save()
        self.act(blog, 'approve', user=self.admin)
        blog.refresh_from_db()
        self.assertEqual((blog.title, blog.excerpt), ('Author title', 'Admin excerpt.'))

    def test_approve_notifies_the_author_and_logs(self):
        video = make_video(self.author, status='published')
        self.submitted(video)
        mail.outbox.clear()
        self.act(video, 'approve', user=self.admin)

        note = Notification.objects.get(recipient=self.author)
        self.assertEqual(note.kind, Notification.Kind.PUBLISHED)
        self.assertEqual(note.title, f'Your changes to "A better title" were published')
        self.assertEqual(note.link, f'/videos/{video.pk}/edit')
        self.assertEqual(len(mail.outbox), 1)

        activity = ContentActivity.objects.get(object_id=video.pk, action=Action.REVISION_APPROVED)
        self.assertEqual(activity.actor, self.admin)
        self.assertEqual(activity.changed_fields, ['title'])

    def test_archived_items_say_approved(self):
        video = make_video(self.author, status='archived')
        self.submitted(video)
        self.act(video, 'approve', user=self.admin)
        self.assertIn('were approved', Notification.objects.get(recipient=self.author).title)

    def test_only_admins_approve_or_reject(self):
        blog = make_blog(self.author, status='published')
        self.submitted(blog)
        self.assertEqual(self.act(blog, 'approve').status_code, 403)
        self.assertEqual(self.act(blog, 'request-changes', data={'reason': 'x'}).status_code, 403)
        self.assertEqual(self.act(blog, 'reject', data={'reason': 'x'}).status_code, 403)
        self.assertEqual(Revision.objects.get().status, 'pending')

    def test_only_pending_revisions(self):
        blog = make_blog(self.author, status='published')
        self.put(blog, {'title': 'New'})
        Revision.objects.update(status='changes_requested')   # visible to admins, but not pending
        self.assertEqual(self.act(blog, 'approve', user=self.admin).status_code, 400)
        self.assertEqual(self.act(blog, 'request-changes', user=self.admin, data={'reason': 'x'}).status_code, 400)
        self.assertEqual(self.act(blog, 'reject', user=self.admin, data={'reason': 'x'}).status_code, 400)

    def test_approve_rechecks_the_merged_result(self):
        video = make_video(self.author, status='published')
        self.submitted(video)
        video.thumbnail = None    # the live image was deleted after submission
        video.save()
        response = self.act(video, 'approve', user=self.admin)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['thumbnail'], 'Add a thumbnail before publishing.')

    def test_approving_a_new_link(self):
        self.patch('apps.revisions.serializers.verify_embed')
        video = make_video(self.author, status='published')
        self.submitted(video, {'source_url': NEW_URL})
        self.act(video, 'approve', user=self.admin)
        video.refresh_from_db()
        self.assertEqual((video.source_url, video.provider, video.external_id), (NEW_URL, 'vimeo', '123456789'))

    def test_approve_and_reject_lock_the_revision(self):
        blog = make_blog(self.author, status='published')
        self.submitted(blog)
        with mock.patch('apps.revisions.services.Revision.objects.select_for_update',
                        wraps=Revision.objects.select_for_update) as lock:
            self.act(blog, 'approve', user=self.admin)
        lock.assert_called()


class RejectWithdrawTests(RevisionTestCase):

    def test_request_changes_and_reject_need_a_reason(self):
        blog = make_blog(self.author, status='published')
        self.submitted(blog)
        for action in ('request-changes', 'reject'):
            with self.subTest(action=action):
                response = self.act(blog, action, user=self.admin, data={'reason': '  '})
                self.assertEqual(response.status_code, 400)
                self.assertIn('reason', response.data)
        self.assertEqual(Revision.objects.get().status, 'pending')

    def test_request_changes_then_edit_and_resubmit(self):
        blog = make_blog(self.author, status='published')
        self.submitted(blog)
        mail.outbox.clear()
        response = self.act(blog, 'request-changes', user=self.admin, data={'reason': 'Check the spelling.'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['status'], 'changes_requested')

        note = Notification.objects.get(recipient=self.author)
        self.assertEqual((note.kind, note.message), (Notification.Kind.CHANGES_REQUESTED, 'Check the spelling.'))
        self.assertIn('need changes', note.title)
        self.assertEqual(note.link, f'/blogs/{blog.pk}/edit')
        self.assertEqual(len(mail.outbox), 1)
        self.assertTrue(ContentActivity.objects.filter(
            object_id=blog.pk, action=Action.REVISION_CHANGES_REQUESTED, note='Check the spelling.').exists())

        blog.refresh_from_db()
        self.assertEqual(blog.status, 'published')   # the live item is untouched

        # still open: the author edits and resubmits
        self.assertEqual(self.put(blog, {'title': 'Spelt right'}).status_code, 200)
        self.assertEqual(self.act(blog, 'submit').data['status'], 'pending')

    def test_reject_closes_the_revision(self):
        blog = make_blog(self.author, status='published', title='Live title')
        self.submitted(blog, {'title': 'Proposed title'})
        revision = Revision.objects.get()
        mail.outbox.clear()

        response = self.act(blog, 'reject', user=self.admin, data={'reason': 'Not a change we want.'})
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['status'], 'rejected')
        self.assertEqual(response.data['rejection_reason'], 'Not a change we want.')

        # the live item stays as it is
        blog.refresh_from_db()
        self.assertEqual((blog.status, blog.title), ('published', 'Live title'))

        note = Notification.objects.get(recipient=self.author)
        self.assertEqual((note.kind, note.message), (Notification.Kind.REJECTED, 'Not a change we want.'))
        self.assertIn("weren't accepted", note.title)
        self.assertEqual(note.link, f'/blogs?view={blog.pk}')
        self.assertEqual(len(mail.outbox), 1)
        self.assertTrue(ContentActivity.objects.filter(
            object_id=blog.pk, action=Action.REVISION_REJECTED, note='Not a change we want.').exists())

        # closed: it can't be resubmitted, and the item has no open revision
        revision.refresh_from_db()
        self.assertFalse(revision.is_open)
        self.assertEqual(self.act(blog, 'submit').status_code, 404)
        self.assertEqual(self.client.get(self.url(blog)).status_code, 404)

        # the author is free to propose something new
        self.assertEqual(self.put(blog, {'title': 'Another idea'}).status_code, 201)

    def test_reject_lets_go_of_the_new_files(self):
        video = make_video(self.author, status='published')
        self.put(video, {'title': 'New'})
        revision = Revision.objects.get()
        image = make_image(self.author)
        Revision.objects.filter(pk=revision.pk).update(image=image, status='pending', submitted_at=revision.created_at)

        self.act(video, 'reject', user=self.admin, data={'reason': 'No.'})
        revision.refresh_from_db()
        self.assertIsNone(revision.image)
        self.assertEqual(revision.status, 'rejected')

    def test_withdraw_goes_back_to_draft(self):
        blog = make_blog(self.author, status='published')
        self.submitted(blog)
        response = self.act(blog, 'withdraw')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['status'], 'draft')
        self.assertIsNone(response.data['submitted_at'])
        self.assertEqual(self.act(blog, 'withdraw').status_code, 400)   # not in review now

    def test_only_the_author_withdraws_or_discards(self):
        blog = make_blog(self.author, status='published')
        self.submitted(blog)
        self.assertEqual(self.act(blog, 'withdraw', user=self.admin).status_code, 403)
        self.login(self.admin)
        self.assertEqual(self.client.delete(self.url(blog)).status_code, 403)

    def test_discard_closes_it_and_lets_go_of_files(self):
        blog = make_blog(self.author, status='published')
        image = make_image(self.author)
        self.submitted(blog, {'cover_image': str(image.pk)})
        self.login(self.author)
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.client.delete(self.url(blog)).status_code, 204)

        revision = Revision.objects.get()
        self.assertEqual((revision.status, revision.image), ('withdrawn', None))
        self.assertTrue(ContentActivity.objects.filter(object_id=blog.pk, action=Action.REVISION_DISCARDED).exists())
        self.assertIsNone(self.item_detail(blog, self.author)['open_revision'])
        self.assertEqual(self.put(blog, {'title': 'Fresh start'}).status_code, 201)


class LiveItemChangesTests(RevisionTestCase):

    def test_deleting_the_item_deletes_its_revisions(self):
        # admins archive before deleting; the revision is still open then
        video = make_video(self.author, status='archived')
        self.submitted(video)
        self.login(self.admin)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.delete(reverse('video-detail', args=[video.pk]))
        self.assertEqual(response.status_code, 204)
        self.assertFalse(Revision.objects.exists())

    def test_archiving_leaves_the_revision_open(self):
        blog = make_blog(self.author, status='published')
        self.submitted(blog)
        self.login(self.admin)
        response = self.client.post(reverse('blog-archive', args=[blog.pk]), {}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(Revision.objects.get().status, 'pending')

        self.act(blog, 'approve', user=self.admin)
        blog.refresh_from_db()
        self.assertEqual((blog.title, blog.status), ('A better title', 'archived'))


class ImageUseTests(RevisionTestCase):

    def setUp(self):
        super().setUp()
        self.patch('apps.media_assets.storage.delete_objects')
        self.patch('apps.media_assets.storage.invalidate_cdn')

    def test_usage_includes_open_revisions(self):
        blog = make_blog(self.author, status='published')
        image = make_image(self.author)
        revision = self.submitted(blog, {'cover_image': str(image.pk)})
        self.login(self.admin)
        data = self.client.get(reverse('media-usage', args=[image.pk])).data
        self.assertEqual(data['total'], 1)
        self.assertEqual(data['items'], [{
            'kind': 'blog_revision', 'id': str(revision.pk), 'title': blog.title,
            'status': 'pending', 'field': 'cover_image',
        }])

    def test_deleting_a_proposed_image_falls_back_to_the_live_one(self):
        video = make_video(self.author, status='published')
        image = make_image(self.author)
        self.put(video, {'thumbnail': str(image.pk), 'title': 'New'})
        self.login(self.author)
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.client.delete(reverse('media-detail', args=[image.pk])).status_code, 204)

        revision = Revision.objects.get()
        self.assertEqual(revision.image_id, video.thumbnail_id)
        self.assertEqual(revision.changed_fields, ['title'])

    def test_closed_revisions_do_not_hold_images(self):
        blog = make_blog(self.author, status='published')
        image = make_image(self.author)
        self.submitted(blog, {'cover_image': str(image.pk)})
        self.act(blog, 'approve', user=self.admin)
        self.assertIsNone(Revision.objects.get().image)
        blog.refresh_from_db()
        self.assertEqual(blog.cover_image, image)


class ReviewQueueTests(RevisionTestCase):

    def queue(self, **params):
        self.login(self.admin)
        response = self.client.get(reverse('review-queue'), params)
        self.assertEqual(response.status_code, 200)
        return response.data

    def test_pending_revisions_are_in_the_queue_with_a_diff(self):
        pending_blog = make_blog(self.author, status='pending')
        video = make_video(self.author, status='published')
        revision = self.submitted(video, {'title': 'Video title v2'})

        data = self.queue()
        self.assertEqual(data['count'], 2)
        self.assertEqual(data['counts'], {'blog': 1, 'video': 0, 'revision': 1, 'total': 2})
        kinds = {row['kind']: row['item'] for row in data['results']}
        self.assertEqual(kinds['blog']['id'], str(pending_blog.pk))
        item = kinds['video_revision']
        self.assertEqual(item['id'], str(revision.pk))
        self.assertEqual(item['item']['id'], str(video.pk))
        self.assertEqual(item['diff'], [{'field': 'title', 'label': 'title', 'old': video.title, 'new': 'Video title v2'}])

    def test_drafts_and_closed_revisions_are_not_in_the_queue(self):
        self.put(make_blog(self.author, status='published'), {'title': 'Draft'})
        blog = make_blog(self.author, status='published')
        self.submitted(blog)
        self.act(blog, 'approve', user=self.admin)
        self.assertEqual(self.queue()['count'], 0)

    def test_paging_and_type_filter(self):
        for _ in range(3):
            make_blog(self.author, status='pending')
        for _ in range(4):
            self.submitted(make_blog(self.author, status='published'))

        first = self.queue(page_size=5)
        second = self.queue(page_size=5, page=2)
        self.assertEqual(first['count'], 7)
        ids = [row['item']['id'] for row in first['results'] + second['results']]
        self.assertEqual(len(ids), 7)
        self.assertEqual(len(set(ids)), 7)

        only = self.queue(type='revision')
        self.assertEqual(only['count'], 4)
        self.assertEqual({row['kind'] for row in only['results']}, {'blog_revision'})
        self.assertEqual(only['counts']['blog'], 3)   # counts always show every type

    def test_search_finds_revisions_by_item_title_or_author(self):
        blog = make_blog(self.author, status='published', title='Kayaking the Abel Tasman')
        self.submitted(blog, {'title': 'Kayaking Abel Tasman'})
        self.assertEqual(self.queue(search='abel')['counts']['revision'], 1)
        self.assertEqual(self.queue(search=self.author.name)['counts']['revision'], 1)
        self.assertEqual(self.queue(search='nothing')['count'], 0)

    def test_dashboard_summary_counts_revisions(self):
        make_video(self.author, status='pending')
        blog = make_blog(self.author, status='published')
        self.submitted(blog)
        self.login(self.admin)
        review = self.client.get(reverse('dashboard-summary')).data['review']
        self.assertEqual((review['count'], review['revision_count']), (2, 1))
        self.assertIn('blog_revision', {item['kind'] for item in review['items']})

    def test_daily_digest_includes_revisions(self):
        from apps.accounts.models import User
        User.objects.filter(pk=self.admin.pk).update(approval_status=User.ApprovalStatus.APPROVED)
        blog = make_blog(self.author, status='published')
        self.submitted(blog)
        mail.outbox.clear()
        with self.captureOnCommitCallbacks(execute=True):   # send_email waits for the commit
            call_command('send_admin_digest', stdout=mock.Mock())
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('1 to review', mail.outbox[0].subject)
        self.assertIn('changes to a blog', mail.outbox[0].body)


class RevisionFileTests(ReplacementTestCase):
    """A new video file proposed in a revision."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch('apps.public.signals.revalidate_public_site')
        self.addCleanup(patcher.stop)
        patcher.start()
        self.video = make_video(self.author, status='published', source_type='upload')
        self.old = self.video.media_asset

    def open_revision(self):
        self.login(self.author)
        response = self.client.put(reverse('video-revision', args=[self.video.pk]), {'title': 'New'}, format='json')
        return Revision.objects.get(pk=response.data['id'])

    def upload(self, revision, user=None):
        self.login(user or self.author)
        return self.client.post(reverse('media-video-upload-start'), {
            'video': str(self.video.pk), 'revision': str(revision.pk),
            'file_name': 'new.mp4', 'file_size': 5 * 1024 * 1024, 'mime_type': 'video/mp4',
        }, format='json')

    def complete(self, asset_id):
        return self.client.post(reverse('media-video-upload-complete', args=[asset_id]),
                                {'parts': [{'part_number': 1, 'etag': '"a"'}]}, format='json')

    def post(self, action, user):
        self.login(user)
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(reverse(f'video-revision-{action}', args=[self.video.pk]), {}, format='json')

    def test_the_file_goes_to_the_revision_only(self):
        aws = self.aws()
        revision = self.open_revision()
        response = self.upload(revision)
        self.assertEqual(response.status_code, 201, response.data)
        asset_id = response.data['asset']['id']
        self.assertEqual(self.complete(asset_id).status_code, 200)

        revision.refresh_from_db()
        self.video.refresh_from_db()
        self.assertEqual(str(revision.media_asset_id), asset_id)
        self.assertIn('media_asset', revision.changed_fields)
        self.assertEqual((self.video.media_asset, self.video.pending_media_asset), (self.old, None))

        # processing finishes: still not live
        self.finish(revision.media_asset)
        self.video.refresh_from_db()
        self.assertEqual(self.video.media_asset, self.old)
        aws.copy_object.assert_not_called()

    def test_only_the_author_and_only_an_open_revision(self):
        self.aws()
        revision = self.open_revision()
        self.assertEqual(self.upload(revision, user=self.admin).status_code, 400)
        Revision.objects.update(status='approved')
        response = self.upload(revision)
        self.assertEqual(response.status_code, 400)
        self.assertIn('revision', response.data)

    def test_submit_while_processing_but_approve_waits(self):
        aws = self.aws(job={'Status': 'PROGRESSING'})
        revision = self.open_revision()
        asset_id = self.upload(revision).data['asset']['id']
        self.complete(asset_id)

        self.assertEqual(self.post('submit', self.author).status_code, 200)
        response = self.post('approve', self.admin)
        self.assertEqual(response.status_code, 400)
        self.assertIn('still processing', response.data['media_asset'])
        self.assertEqual(Revision.objects.get().status, 'pending')

        # the admin's review shows a signed preview once it's ready
        aws.get_job.return_value = None
        aws.get_job.side_effect = None
        from apps.videos.tests.test_replacements import complete_job
        aws.get_job.return_value = complete_job()
        self.finish(Media_asset.objects.get(pk=asset_id))
        self.login(self.admin)
        diff = self.client.get(reverse('video-revision', args=[self.video.pk])).data['diff']
        media = {d['field']: d for d in diff}['media_asset']
        self.assertEqual(media['new']['mp4_url'], 'https://signed.example.test/preview')
        self.assertEqual(media['old']['id'], str(self.old.pk))

    def test_approve_swaps_the_file_new_first(self):
        aws = self.aws()
        revision = self.open_revision()
        new = make_video_asset(self.author, duration=None)
        new.duration = 41
        new.save()
        Revision.objects.filter(pk=revision.pk).update(media_asset=new)
        self.assertEqual(self.post('submit', self.author).status_code, 200)

        response = self.post('approve', self.admin)
        self.assertEqual(response.status_code, 200, response.data)

        self.video.refresh_from_db()
        self.assertEqual((self.video.media_asset, self.video.status), (new, 'published'))
        self.assertEqual(self.video.duration, 41)
        calls = [c[0] for c in aws.mock_calls if c[0] in ('copy_object', 'delete_objects')]
        self.assertEqual(calls[0], 'copy_object')      # new files public first
        self.assertEqual(calls[-1], 'delete_objects')  # then the old ones removed
        aws.invalidate_cdn.assert_called()
        self.assertIsNone(Revision.objects.get().media_asset)

    def test_a_failed_file_blocks_approval_and_can_be_dropped(self):
        self.aws()
        revision = self.open_revision()
        failed = make_video_asset(self.author, status=Media_asset.Status.FAILED, failure_reason='Bad file.')
        Revision.objects.filter(pk=revision.pk).update(media_asset=failed, status='pending', changed_fields=['title', 'media_asset'])
        response = self.post('approve', self.admin)
        self.assertEqual(response.status_code, 400)
        self.assertIn('failed', response.data['media_asset'])

        self.login(self.author)
        response = self.client.put(reverse('video-revision', args=[self.video.pk]), {'media_asset': None}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['changed_fields'], ['title'])
        self.assertIsNotNone(response.data['edited_after_submission_at'])
        self.assertEqual(self.post('approve', self.admin).status_code, 200)

    def test_a_cancelled_upload_is_dropped_from_the_revision(self):
        self.aws()
        revision = self.open_revision()
        asset_id = self.upload(revision).data['asset']['id']
        self.patch_abort = mock.patch('apps.media_assets.storage.abort_multipart_upload')
        self.addCleanup(self.patch_abort.stop)
        self.patch_abort.start()
        response = self.client.post(reverse('media-video-upload-abort', args=[asset_id]))
        self.assertIn(response.status_code, (200, 204), response.data)
        revision.refresh_from_db()
        self.assertIsNone(revision.media_asset)
        self.assertEqual(revision.changed_fields, ['title'])

    def test_discarding_lets_cleanup_remove_the_file(self):
        from apps.media_assets.management.commands.cleanup_media import UNREFERENCED
        self.aws()
        revision = self.open_revision()
        asset_id = self.upload(revision).data['asset']['id']
        self.assertFalse(Media_asset.objects.filter(pk=asset_id, **UNREFERENCED).exists())

        self.login(self.author)
        self.assertEqual(self.client.delete(reverse('video-revision', args=[self.video.pk])).status_code, 204)
        self.assertTrue(Media_asset.objects.filter(pk=asset_id, **UNREFERENCED).exists())

    def test_processing_failure_notifies_the_author(self):
        self.aws(job={'Status': 'ERROR', 'ErrorMessage': 'bad'})
        revision = self.open_revision()
        asset_id = self.upload(revision).data['asset']['id']
        self.complete(asset_id)
        self.finish(Media_asset.objects.get(pk=asset_id))
        revision.refresh_from_db()
        self.assertEqual(revision.media_asset.status, Media_asset.Status.FAILED)   # kept, so the form shows why
        self.assertTrue(Notification.objects.filter(
            recipient=self.author, kind=Notification.Kind.VIDEO_FAILED).exists())
        self.video.refresh_from_db()
        self.assertEqual(self.video.media_asset, self.old)
