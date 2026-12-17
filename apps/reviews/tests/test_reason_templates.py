"""Review reason templates: admin-only CRUD, ordering and the seeded defaults."""

from django.urls import reverse

from apps.core.tests.helpers import UnboxAPITestCase, make_admin, make_blog, make_super_admin, make_user
from apps.reviews.models import ReviewReasonTemplate


class ReasonTemplateTests(UnboxAPITestCase):

    def setUp(self):
        super().setUp()
        self.admin = make_admin()
        self.contributor = make_user()

    def list(self, user=None, **params):
        self.login(user or self.admin)
        return self.client.get(reverse('review-reasons'), params)

    def create(self, title='Blurry', text='The video is blurry.'):
        self.login(self.admin)
        return self.client.post(reverse('review-reasons'), {'title': title, 'text': text}, format='json')

    def detail(self, template):
        return reverse('review-reason-detail', args=[template.pk])

    def test_defaults_are_seeded_in_order(self):
        titles = [row['title'] for row in self.list().data]
        self.assertEqual(titles[:4], [
            'Video is too long', 'Thumbnail is unclear', 'Missing location or context', 'Not about New Zealand',
        ])
        self.assertIn('60 seconds', self.list().data[0]['text'])
        self.assertTrue(all(row['is_active'] for row in self.list().data))

    def test_admins_only(self):
        template = ReviewReasonTemplate.objects.first()
        self.assertEqual(self.list(user=self.contributor).status_code, 403)
        self.login(self.contributor)
        self.assertEqual(self.client.post(reverse('review-reasons'), {'title': 'x', 'text': 'y'}).status_code, 403)
        self.assertEqual(self.client.patch(self.detail(template), {'title': 'x'}).status_code, 403)
        self.assertEqual(self.client.delete(self.detail(template)).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(reverse('review-reasons')).status_code, 401)

        # every admin, not only super admins
        self.assertEqual(self.list(user=make_super_admin()).status_code, 200)

    def test_create_goes_to_the_end_and_records_who(self):
        count = ReviewReasonTemplate.objects.count()
        response = self.create(title='  Blurry  ', text='  The video is blurry.  ')
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual((response.data['title'], response.data['text']), ('Blurry', 'The video is blurry.'))
        self.assertEqual(response.data['order'], count)
        self.assertEqual(ReviewReasonTemplate.objects.get(pk=response.data['id']).created_by, self.admin)
        self.assertEqual(self.list().data[-1]['title'], 'Blurry')

    def test_title_and_text_are_required(self):
        response = self.create(title='  ', text='')
        self.assertEqual(response.status_code, 400)
        self.assertIn('title', response.data)
        self.assertIn('text', response.data)

        response = self.create(text='x' * (ReviewReasonTemplate.TEXT_MAX + 1))
        self.assertEqual(response.status_code, 400)
        self.assertIn('text', response.data)

    def test_edit_and_deactivate(self):
        template = ReviewReasonTemplate.objects.first()
        self.login(self.admin)
        response = self.client.patch(self.detail(template), {'text': 'New text.', 'is_active': False}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        template.refresh_from_db()
        self.assertEqual((template.text, template.is_active), ('New text.', False))

        # the pickers ask for active ones only; Settings sees all
        active_ids = [row['id'] for row in self.list(active='true').data]
        self.assertNotIn(str(template.pk), active_ids)
        self.assertIn(str(template.pk), [row['id'] for row in self.list().data])

    def test_order_cannot_be_set_by_edit(self):
        template = ReviewReasonTemplate.objects.first()
        self.login(self.admin)
        self.client.patch(self.detail(template), {'order': 99}, format='json')
        template.refresh_from_db()
        self.assertEqual(template.order, 0)

    def test_reorder(self):
        ids = [row['id'] for row in self.list().data]
        reversed_ids = list(reversed(ids))
        response = self.client.post(reverse('review-reasons-reorder'), {'ids': reversed_ids}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual([row['id'] for row in response.data], reversed_ids)
        self.assertEqual([row['id'] for row in self.list().data], reversed_ids)

    def test_reorder_needs_the_whole_current_list(self):
        ids = [row['id'] for row in self.list().data]
        for bad in (ids[:-1], ids + [ids[0]], ids[:-1] + ['00000000-0000-0000-0000-000000000000'], []):
            with self.subTest(bad=len(bad)):
                response = self.client.post(reverse('review-reasons-reorder'), {'ids': bad}, format='json')
                self.assertEqual(response.status_code, 400)
        self.login(self.contributor)
        self.assertEqual(self.client.post(reverse('review-reasons-reorder'), {'ids': ids}, format='json').status_code, 403)

    def test_delete_leaves_past_reasons_alone(self):
        # the reason on an item is plain text: deleting the template changes nothing there
        template = ReviewReasonTemplate.objects.first()
        blog = make_blog(status='rejected', rejection_reason=template.text)
        self.login(self.admin)
        self.assertEqual(self.client.delete(self.detail(template)).status_code, 204)
        self.assertFalse(ReviewReasonTemplate.objects.filter(pk=template.pk).exists())
        blog.refresh_from_db()
        self.assertIn('60 seconds', blog.rejection_reason)

    def test_put_is_not_offered(self):
        template = ReviewReasonTemplate.objects.first()
        self.login(self.admin)
        response = self.client.put(self.detail(template), {'title': 'x', 'text': 'y'}, format='json')
        self.assertEqual(response.status_code, 405)
