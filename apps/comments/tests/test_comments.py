"""Review comments: who sees what, who can do what, and who is told."""

from datetime import timedelta
from unittest import mock

from django.core import mail
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from apps.comments.models import ReviewComment
from apps.core.tests.helpers import UnboxAPITestCase, make_admin, make_blog, make_user, make_video
from apps.notifications.models import Notification
from apps.revisions.models import Revision


class CommentTestCase(UnboxAPITestCase):

    def setUp(self):
        super().setUp()
        self.author = make_user(name='Aroha')
        self.admin = make_admin(name='Mere')
        self.other_admin = make_admin(name='Tama')
        self.stranger = make_user()
        self.blog = make_blog(self.author, status='pending', title='Kaikoura whales')

    def url(self, target=None):
        target = target or self.blog
        if isinstance(target, Revision):
            return reverse('revision-comments', args=[target.pk])
        return reverse(f'{target._meta.model_name}-comments', args=[target.pk])

    def post(self, user, body='Please add the location.', target=None, **extra):
        self.login(user)
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(self.url(target), {'body': body, **extra}, format='json')

    def get(self, user, target=None):
        self.login(user)
        return self.client.get(self.url(target))

    def detail(self, comment):
        return reverse('comment-detail', args=[comment.pk])


class VisibilityTests(CommentTestCase):

    def test_author_never_sees_internal_notes(self):
        self.post(self.admin, 'For the author.')
        self.post(self.admin, 'Between admins: check the music rights.', internal=True)
        self.post(self.author, 'Done, thanks.')

        bodies = [row['body'] for row in self.get(self.author).data]
        self.assertEqual(bodies, ['For the author.', 'Done, thanks.'])

        bodies = [row['body'] for row in self.get(self.other_admin).data]
        self.assertEqual(bodies, ['For the author.', 'Between admins: check the music rights.', 'Done, thanks.'])

    def test_internal_note_detail_is_hidden_from_the_author(self):
        self.post(self.admin, 'Internal.', internal=True)
        note = ReviewComment.objects.get()
        self.login(self.author)
        self.assertEqual(self.client.delete(self.detail(note)).status_code, 404)
        self.assertEqual(self.client.patch(self.detail(note), {'body': 'x'}, format='json').status_code, 404)

    def test_others_cannot_see_or_comment(self):
        self.post(self.admin, 'Hello.')
        self.assertEqual(self.get(self.stranger).status_code, 404)
        self.assertEqual(self.post(self.stranger, 'Hi').status_code, 404)

    def test_admins_cannot_comment_on_someone_elses_draft(self):
        draft = make_blog(self.author, status='draft')
        self.assertEqual(self.post(self.admin, target=draft).status_code, 404)

    def test_newest_last_with_writer_details(self):
        self.post(self.admin, 'First.')
        self.post(self.author, 'Second.')
        rows = self.get(self.author).data
        self.assertEqual([row['body'] for row in rows], ['First.', 'Second.'])
        self.assertEqual((rows[0]['author_name'], rows[0]['author_role'], rows[0]['is_mine']), ('Mere', 'admin', False))
        self.assertEqual((rows[1]['author_role'], rows[1]['is_mine'], rows[1]['can_edit']), ('contributor', True, True))

    def test_videos_and_revisions(self):
        video = make_video(self.author, status='pending')
        self.assertEqual(self.post(self.admin, target=video).status_code, 201)
        self.assertEqual(len(self.get(self.author, target=video).data), 1)

        published = make_blog(self.author, status='published')
        revision = Revision.objects.create(blog=published, author=self.author, status='pending', title='New')
        self.assertEqual(self.post(self.admin, 'About your changes.', target=revision).status_code, 201)
        self.assertEqual([r['body'] for r in self.get(self.author, target=revision).data], ['About your changes.'])
        # the revision's comments are its own, not the item's
        self.assertEqual(self.get(self.author, target=published).data, [])

    def test_draft_revisions_stay_private(self):
        published = make_blog(self.author, status='published')
        revision = Revision.objects.create(blog=published, author=self.author, status='draft')
        self.assertEqual(self.get(self.admin, target=revision).status_code, 404)
        self.assertEqual(self.get(self.author, target=revision).status_code, 200)


class PermissionTests(CommentTestCase):

    def test_only_admins_write_internal_notes(self):
        response = self.post(self.author, 'Sneaky.', internal=True)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['internal'], 'Only admins can add internal notes.')
        self.assertFalse(ReviewComment.objects.exists())

    def test_body_is_required_and_trimmed(self):
        response = self.post(self.admin, '   ')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data['body'][0], 'Write a comment first.')
        self.assertEqual(self.post(self.admin, '  Hi  ').data['body'], 'Hi')
        response = self.post(self.admin, 'x' * (ReviewComment.BODY_MAX + 1))
        self.assertEqual(response.status_code, 400)

    def test_writer_edits_within_15_minutes(self):
        comment_id = self.post(self.author, 'Typo hree.').data['id']
        comment = ReviewComment.objects.get(pk=comment_id)
        self.login(self.author)
        response = self.client.patch(self.detail(comment), {'body': 'Typo here.'}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['body'], 'Typo here.')
        self.assertIsNotNone(response.data['edited_at'])

        later = timezone.now() + timedelta(minutes=16)
        with mock.patch('apps.comments.services.timezone.now', return_value=later):
            response = self.client.patch(self.detail(comment), {'body': 'Too late.'}, format='json')
            self.assertEqual(response.status_code, 403)
            self.assertEqual(str(response.data['detail']), 'Comments can only be changed for 15 minutes after posting.')
            self.assertEqual(self.client.delete(self.detail(comment)).status_code, 403)

    def test_nobody_edits_someone_elses_comment(self):
        comment = ReviewComment.objects.get(pk=self.post(self.admin, 'From Mere.').data['id'])
        for user in (self.author, self.other_admin):
            with self.subTest(user=user.name):
                self.login(user)
                response = self.client.patch(self.detail(comment), {'body': 'Changed.'}, format='json')
                self.assertEqual(response.status_code, 403)
        self.login(self.author)
        self.assertEqual(self.client.delete(self.detail(comment)).status_code, 403)

    def test_internal_flag_cannot_be_changed(self):
        comment = ReviewComment.objects.get(pk=self.post(self.admin, 'Internal.', internal=True).data['id'])
        self.login(self.admin)
        self.client.patch(self.detail(comment), {'body': 'Still internal.', 'internal': False}, format='json')
        comment.refresh_from_db()
        self.assertTrue(comment.internal)

    def test_admins_delete_any_comment_any_time(self):
        comment = ReviewComment.objects.get(pk=self.post(self.author, 'Rude words.').data['id'])
        later = timezone.now() + timedelta(days=3)
        self.login(self.other_admin)
        with mock.patch('apps.comments.services.timezone.now', return_value=later):
            self.assertEqual(self.client.delete(self.detail(comment)).status_code, 204)
        self.assertFalse(ReviewComment.objects.exists())

    def test_comments_go_with_the_item(self):
        self.post(self.admin, 'Hello.')
        self.blog.delete()
        self.assertFalse(ReviewComment.objects.exists())

    def test_the_database_wants_exactly_one_target(self):
        video = make_video(self.author)
        for targets in ({}, {'blog': self.blog, 'video': video}):
            with self.subTest(targets=list(targets)), self.assertRaises(IntegrityError), transaction.atomic():
                ReviewComment.objects.create(author=self.admin, body='x', **targets)


class NotificationTests(CommentTestCase):

    def test_admin_comment_tells_the_author_with_email(self):
        mail.outbox.clear()
        self.post(self.admin, 'Please add the location.')
        note = Notification.objects.get(recipient=self.author)
        self.assertEqual(note.kind, Notification.Kind.COMMENT)
        self.assertEqual(note.title, 'New comment on your blog "Kaikoura whales"')
        self.assertEqual(note.message, 'Mere: Please add the location.')
        self.assertEqual(note.link, f'/blogs?view={self.blog.pk}')
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.author.email])

    def test_no_email_when_the_author_turned_them_off(self):
        self.author.email_notifications = False
        self.author.save()
        mail.outbox.clear()
        self.post(self.admin)
        self.assertTrue(Notification.objects.filter(recipient=self.author).exists())
        self.assertEqual(len(mail.outbox), 0)

    def test_internal_notes_tell_nobody(self):
        self.post(self.admin, 'Between us.', internal=True)
        self.assertFalse(Notification.objects.exists())

    def test_reply_tells_the_admins_who_commented(self):
        self.post(self.admin, 'Please add the location.')
        self.post(self.other_admin, 'Internal thought.', internal=True)
        bystander = make_admin()
        Notification.objects.all().delete()
        mail.outbox.clear()

        self.post(self.author, 'Added it, thanks!')
        recipients = set(Notification.objects.values_list('recipient', flat=True))
        self.assertEqual(recipients, {self.admin.pk, self.other_admin.pk})
        self.assertNotIn(bystander.pk, recipients)
        note = Notification.objects.get(recipient=self.admin)
        self.assertEqual((note.title, note.message), ('Aroha replied on "Kaikoura whales"', 'Added it, thanks!'))
        self.assertEqual(len(mail.outbox), 0)   # in-app only for admins

    def test_reply_with_no_admins_yet_tells_nobody(self):
        self.post(self.author, 'Any news?')
        self.assertFalse(Notification.objects.exists())

    def test_revision_links(self):
        published = make_blog(self.author, status='published', title='Lake Tekapo')
        revision = Revision.objects.create(blog=published, author=self.author, status='pending', title='New')
        self.post(self.admin, 'One thing.', target=revision)
        note = Notification.objects.get(recipient=self.author)
        self.assertEqual(note.title, 'New comment on your changes to blog "Lake Tekapo"')
        self.assertEqual(note.link, f'/blogs/{published.pk}/edit')

        self.post(self.author, 'Fixed.', target=revision)
        note = Notification.objects.get(recipient=self.admin)
        self.assertEqual(note.link, f'/admin/review?view=revision:{revision.pk}')
