"""
Who may do what, in which status. One table, checked twice: against the rule
functions directly, and end to end through the blog API (404 when the item
isn't visible to the user, 403 when it is but the action is refused).
"""

from django.urls import reverse

from apps.accounts.models import User
from apps.blogs.models import Blog
from apps.core.tests.helpers import STATUSES, UnboxAPITestCase, UnboxTestCase, make_admin, make_blog, make_user, make_video
from apps.moderation.rules import get_delete_denial, get_edit_denial, get_transition_denial, get_view_denial

D, P, PUB, C, R, A = STATUSES   # C: changes requested (back with the author); R: rejected (final)
ALL = set(STATUSES)

ROLES = ('author_contributor', 'other_contributor', 'author_admin', 'other_admin')
TRANSITIONS = ('submit', 'withdraw', 'publish', 'request_changes', 'reject', 'archive', 'restore')
ACTIONS = TRANSITIONS + ('edit', 'delete')

# role -> statuses in which the action is allowed (missing role: never)
ALLOWED = {
    'submit': {'author_contributor': {D, C}, 'author_admin': {D, C}},   # a rejection is final
    'withdraw': {'author_contributor': {P}, 'author_admin': {P}},
    'publish': {'author_admin': {D, P}, 'other_admin': {P}},   # admins may publish their own drafts directly
    'request_changes': {'author_admin': {P}, 'other_admin': {P}},
    'reject': {'author_admin': {P}, 'other_admin': {P}},
    'archive': {'author_admin': {PUB}, 'other_admin': {PUB}},
    'restore': {'author_admin': {A}, 'other_admin': {A}},
    'edit': {'author_contributor': {D, P, C}, 'author_admin': ALL, 'other_admin': {P, PUB, A}},
    # the author can still delete a rejected item; admins can too
    'delete': {'author_contributor': {D, C, R}, 'author_admin': {D, C, R, A}, 'other_admin': {C, R, A}},
}

# role -> statuses in which the item is visible at all
VISIBLE = {
    'author_contributor': ALL,
    'author_admin': ALL,
    'other_admin': ALL - {D},     # drafts are private to their author
    'other_contributor': set(),
}

TARGET_STATUS = {
    'submit': P, 'withdraw': D, 'publish': PUB, 'request_changes': C, 'reject': R, 'archive': A, 'restore': PUB,
}


def allowed(action, role, status):
    return status in ALLOWED[action].get(role, set())


class RuleFunctionMatrixTests(UnboxTestCase):
    """Pure rule checks: unsaved objects, no database."""

    def actor_and_author(self, role):
        actor = User(role='admin' if role.endswith('admin') else 'contributor')
        author = actor if role.startswith('author') else User(role='contributor')
        return actor, author

    def denial(self, action, actor, content):
        if action == 'edit':
            return get_edit_denial(actor, content)
        if action == 'delete':
            return get_delete_denial(actor, content)
        return get_transition_denial(actor, content, action)

    def test_matrix(self):
        for action in ACTIONS:
            for role in ROLES:
                for status in STATUSES:
                    with self.subTest(action=action, role=role, status=status):
                        actor, author = self.actor_and_author(role)
                        content = Blog(contributor=author, status=status)
                        denial = self.denial(action, actor, content)
                        if allowed(action, role, status):
                            self.assertIsNone(denial)
                        else:
                            self.assertTrue(denial, 'expected a denial message')

    def test_view_rules(self):
        for role in ROLES:
            for status in STATUSES:
                with self.subTest(role=role, status=status):
                    actor, author = self.actor_and_author(role)
                    denial = get_view_denial(actor, Blog(contributor=author, status=status))
                    self.assertEqual(denial is None, status in VISIBLE[role])

    def test_unknown_transition_refused(self):
        user = User(role='admin')
        self.assertTrue(get_transition_denial(user, Blog(contributor=user, status=P), 'teleport'))


class ApiMatrixTests(UnboxAPITestCase):
    """The same table through the HTTP API (blogs)."""

    def setUp(self):
        super().setUp()
        self.users = {
            'author_contributor': make_user(),
            'other_contributor': make_user(),
            'author_admin': make_admin(),
            'other_admin': make_admin(),
        }
        self.owner_for_others = make_user()

    def request(self, action, blog):
        if action == 'edit':
            return self.client.patch(reverse('blogs', args=[blog.pk]), {'title': 'Changed title'}, format='json')
        if action == 'delete':
            return self.client.delete(reverse('blogs', args=[blog.pk]))
        name = f'blog-{action.replace("_", "-")}'
        return self.client.post(reverse(name, args=[blog.pk]), {'reason': 'Needs work.'}, format='json')

    def expected_code(self, action, role, status):
        if status not in VISIBLE[role]:
            return 404
        if not allowed(action, role, status):
            return 403
        return 204 if action == 'delete' else 200

    def test_matrix(self):
        for action in ACTIONS:
            for role in ROLES:
                actor = self.users[role]
                author = actor if role.startswith('author') else self.owner_for_others
                self.login(actor)
                for status in STATUSES:
                    with self.subTest(action=action, role=role, status=status):
                        blog = make_blog(author, status=status)
                        response = self.request(action, blog)
                        expected = self.expected_code(action, role, status)
                        self.assertEqual(response.status_code, expected, response.data)

                        exists = Blog.objects.filter(pk=blog.pk).first()
                        if action == 'delete':
                            self.assertEqual(exists is None, expected == 204)
                        elif action in TRANSITIONS:
                            self.assertEqual(exists.status, TARGET_STATUS[action] if expected == 200 else status)
                        else:
                            self.assertEqual(exists.title == 'Changed title', expected == 200)

    def test_videos_follow_the_same_rules(self):
        contributor = self.users['author_contributor']
        self.login(contributor)
        video = make_video(contributor, status=P)
        self.assertEqual(self.client.post(reverse('video-publish', args=[video.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse('video-withdraw', args=[video.pk])).status_code, 200)

        self.login(self.users['other_admin'])
        draft = make_video(contributor, status=D)
        self.assertEqual(self.client.get(reverse('video-detail', args=[draft.pk])).status_code, 404)
        pending = make_video(contributor, status=P)
        self.assertEqual(self.client.post(reverse('video-publish', args=[pending.pk])).status_code, 200)
