"""Sign-up, approval, sign-in blocks, super admin guard, cookies, CSRF, password and email flows."""

import re

from django.conf import settings
from django.core import mail
from django.core.exceptions import ValidationError
from django.db.models import ProtectedError
from django.urls import reverse
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken

from apps.accounts.models import User
from apps.accounts.tokens import email_verification_token, encode_uid
from apps.core.tests.helpers import (
    PASSWORD, UnboxAPITestCase, csrf_client, links_in_last_email, login, make_admin, make_blog,
    make_super_admin, make_user, throttle_rates,
)
from apps.notifications.models import Notification

from apps.core.tests.helpers import UnboxAPITestCase, throttle_rates

class LoginThrottleTests(UnboxAPITestCase):
    def test_eleventh_attempt_within_a_minute_is_blocked(self):
        payload = {'email': 'nobody@example.test', 'password': 'wrong-password'}

        with throttle_rates(login='10/minute'):
            for _ in range(10):
                response = self.client.post('/api/v1/auth/login/', payload, format='json')
                self.assertNotEqual(response.status_code, 429)

            response = self.client.post('/api/v1/auth/login/', payload, format='json')
            self.assertEqual(response.status_code, 429)

NEW_PASSWORD = 'Another-Long-Passphrase-42'


def register_payload(**extra):
    data = {
        'name': 'Mere Tane',
        'email': 'Mere.Tane@Example.test',
        'password': PASSWORD,
        'about': 'I film the Otago coast.',
        'agree_to_guidelines': True,
    }
    data.update(extra)
    return data


class RegisterTests(UnboxAPITestCase):
    url = reverse('register')

    def register(self, **extra):
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(self.url, register_payload(**extra), format='json')

    def test_creates_pending_unverified_contributor_and_emails_link(self):
        response = self.register()
        self.assertEqual(response.status_code, 201)
        user = User.objects.get()
        self.assertEqual(
            (user.email, user.role, user.approval_status, user.email_verified, user.is_superuser),
            ('mere.tane@example.test', 'contributor', 'pending', False, False),
        )
        self.assertIsNotNone(user.agreed_to_guidelines_at)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['mere.tane@example.test'])
        self.assertIn('/verify-email?uid=', links_in_last_email(mail.outbox))

    def test_honeypot_pretends_success_and_creates_nothing(self):
        response = self.register(website='http://spam.example')
        self.assertEqual(response.status_code, 201)
        self.assertFalse(User.objects.exists())
        self.assertEqual(mail.outbox, [])

    def test_validation(self):
        cases = {
            'agree_to_guidelines': dict(agree_to_guidelines=False),
            'password': dict(password='short'),
            'name': dict(name='   '),
            'email': dict(email='not-an-email'),
        }
        for field, extra in cases.items():
            with self.subTest(field=field):
                response = self.register(**extra)
                self.assertEqual(response.status_code, 400)
                self.assertIn(field, response.data)
        self.assertFalse(User.objects.exists())

    def test_existing_verified_email_refused_but_unconfirmed_can_retry(self):
        self.register()
        again = self.register(name='Mere Again')
        self.assertEqual(again.status_code, 201)  # unconfirmed: a new link
        self.assertEqual(User.objects.get().name, 'Mere Again')

        User.objects.update(email_verified=True)
        self.assertEqual(self.register().status_code, 400)

    def test_throttled(self):
        with throttle_rates(signup='2/hour'):
            codes = [self.register(email=f'p{i}@example.test').status_code for i in range(3)]
            honeypot = self.register(website='x').status_code
        self.assertEqual(codes, [201, 201, 429])
        self.assertEqual(honeypot, 429)


class VerifyAndApproveTests(UnboxAPITestCase):

    def setUp(self):
        super().setUp()
        self.super_admin = make_super_admin()
        self.admin = make_admin()
        self.inactive_admin = make_admin(is_active=False)
        self.contributor = make_user()
        self.applicant = make_user(approval_status='pending', email_verified=False, about='I write about food.')

    def verify(self, user, token=None):
        payload = {'uid': encode_uid(user), 'token': token or email_verification_token.make_token(user)}
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(reverse('verify-email'), payload, format='json')

    def test_verification_notifies_admins_of_new_application(self):
        response = self.verify(self.applicant)
        self.assertEqual(response.status_code, 200)
        self.applicant.refresh_from_db()
        self.assertTrue(self.applicant.email_verified)

        notified = set(
            Notification.objects.filter(kind=Notification.Kind.NEW_APPLICATION).values_list('recipient', flat=True))
        self.assertEqual(notified, {self.super_admin.pk, self.admin.pk})
        self.assertEqual(Notification.objects.filter(kind='new_application').first().message, 'I write about food.')

    def test_second_click_is_fine_and_notifies_once(self):
        token = email_verification_token.make_token(self.applicant)
        self.verify(self.applicant, token)
        response = self.verify(self.applicant, token)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Notification.objects.filter(kind='new_application').count(), 2)  # one per admin

    def test_bad_token(self):
        response = self.verify(self.applicant, token='1-bad')
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Notification.objects.exists())

    def test_approve(self):
        self.applicant.email_verified = True
        self.applicant.save()
        self.login(self.super_admin)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(reverse('user_approve', args=[self.applicant.pk]))
        self.assertEqual(response.status_code, 200)
        self.applicant.refresh_from_db()
        self.assertEqual((self.applicant.approval_status, self.applicant.approved_by), ('approved', self.super_admin))
        self.assertEqual(mail.outbox[-1].to, [self.applicant.email])

    def test_cannot_approve_unverified(self):
        self.login(self.super_admin)
        response = self.client.post(reverse('user_approve', args=[self.applicant.pk]))
        self.assertEqual(response.status_code, 400)

    def test_decline_deletes_and_emails(self):
        self.login(self.super_admin)
        email = self.applicant.email
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(reverse('user_decline', args=[self.applicant.pk]), {'reason': 'Not a fit.'})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(User.objects.filter(pk=self.applicant.pk).exists())
        self.assertEqual(mail.outbox[-1].to, [email])
        self.assertIn('Not a fit.', mail.outbox[-1].body)

    def test_only_super_admins_manage_users(self):
        for user in (self.admin, self.contributor):
            self.login(user)
            for name in ('user_approve', 'user_decline', 'user_deactivate'):
                with self.subTest(user=user.role, action=name):
                    response = self.client.post(reverse(name, args=[self.applicant.pk]))
                    self.assertEqual(response.status_code, 403)
            self.assertEqual(self.client.get(reverse('users')).status_code, 403)
        self.applicant.refresh_from_db()
        self.assertEqual(self.applicant.approval_status, 'pending')


class BlockedAccountTests(UnboxAPITestCase):

    def login_with_password(self, email, password=PASSWORD):
        return self.client.post(reverse('login'), {'email': email, 'password': password}, format='json')

    def test_pending_user_token_refused(self):
        user = make_user(approval_status='pending')
        self.login(user)
        response = self.client.get(reverse('current_user'))
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.data['code'], 'pending_approval')

    def test_deactivated_user_token_refused(self):
        user = make_user()
        self.login(user)
        self.assertEqual(self.client.get(reverse('current_user')).status_code, 200)
        user.is_active = False
        user.save()
        response = self.client.get(reverse('current_user'))
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.data['code'], 'account_deactivated')

    def test_login_codes(self):
        cases = [
            (make_user(approval_status='pending'), 'pending_approval'),
            (make_user(approval_status='pending', email_verified=False), 'email_unverified'),
            (make_user(is_active=False), 'account_deactivated'),
        ]
        for user, code in cases:
            with self.subTest(code=code):
                response = self.login_with_password(user.email)
                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.data['code'], code)
                self.assertNotIn(settings.AUTH_COOKIE_ACCESS, response.cookies)

    def test_wrong_password_hides_account_state(self):
        user = make_user(is_active=False)
        for email in (user.email, 'nobody@example.test'):
            response = self.login_with_password(email, 'wrong-password')
            self.assertEqual(response.data['code'], 'invalid_credentials')

    def test_deactivating_logs_out_everywhere(self):
        super_admin = make_super_admin()
        user = make_user()
        refresh = login(self.client, user)
        self.login(super_admin)
        self.assertEqual(self.client.post(reverse('user_deactivate', args=[user.pk])).status_code, 200)
        self.assertTrue(BlacklistedToken.objects.filter(token__jti=refresh['jti']).exists())

        self.client.cookies[settings.AUTH_COOKIE_REFRESH] = str(refresh)
        response = self.client.post(reverse('token_refresh'))
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.data['code'], 'account_deactivated')


class SuperAdminGuardTests(UnboxAPITestCase):

    def test_is_super_admin_comes_from_is_superuser(self):
        cases = [(make_super_admin(), True), (make_admin(), False), (make_user(), False)]
        for user, expected in cases:
            with self.subTest(role=user.role, superuser=user.is_superuser):
                self.login(user)
                self.assertIs(self.client.get(reverse('current_user')).data['is_super_admin'], expected)

    def test_users_list_reports_super_admins(self):
        super_admin = make_super_admin()
        admin = make_admin()
        self.login(super_admin)
        rows = {row['id']: row['is_super_admin'] for row in self.client.get(reverse('users')).data['results']}
        self.assertEqual((rows[str(super_admin.pk)], rows[str(admin.pk)]), (True, False))
        self.assertTrue(all('email' in row for row in self.client.get(reverse('users')).data['results']))

    def test_superuser_implies_staff_and_admin_role(self):
        user = make_user()
        user.is_superuser = True
        user.save()
        user.refresh_from_db()
        self.assertEqual((user.is_staff, user.role), (True, 'admin'))

    def test_last_super_admin_cannot_be_deactivated_demoted_or_deleted(self):
        only = make_super_admin()
        for change in ({'is_active': False}, {'is_superuser': False}):
            with self.subTest(change=change):
                user = User.objects.get(pk=only.pk)
                for field, value in change.items():
                    setattr(user, field, value)
                with self.assertRaises(ValidationError):
                    user.save()
        with self.assertRaises(ProtectedError):
            User.objects.get(pk=only.pk).delete()
        self.assertTrue(User.objects.get(pk=only.pk).is_active)

    def test_super_admin_can_be_removed_when_another_exists(self):
        first, second = make_super_admin(), make_super_admin()
        first.is_active = False
        first.save()
        with self.assertRaises(ValidationError):
            second.is_active = False
            second.save()
        first.delete()  # inactive: not protected
        self.assertFalse(User.objects.filter(pk=first.pk).exists())

    def test_super_admins_not_managed_through_api(self):
        actor, other = make_super_admin(), make_super_admin()
        self.login(actor)
        for name in ('user_deactivate', 'user-delete'):
            for target in (actor, other):
                with self.subTest(action=name, self_target=target == actor):
                    response = self.client.post(reverse(name, args=[target.pk]))
                    self.assertEqual(response.status_code, 400)
        self.assertEqual(User.objects.filter(is_superuser=True, is_active=True).count(), 2)

    def test_delete_user_with_content_refused(self):
        actor = make_super_admin()
        author = make_user()
        make_blog(author)
        self.login(actor)
        self.assertEqual(self.client.post(reverse('user-delete', args=[author.pk])).status_code, 400)
        self.assertTrue(User.objects.filter(pk=author.pk).exists())


class CookieAndCsrfTests(UnboxAPITestCase):

    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.browser = csrf_client()

    def csrf_token(self):
        response = self.browser.get(reverse('csrf'))
        return response.data['csrfToken']

    def browser_login(self):
        token = self.csrf_token()
        return self.browser.post(
            reverse('login'), {'email': self.user.email, 'password': PASSWORD},
            format='json', headers={'X-CSRFToken': token},
        )

    def test_login_sets_http_only_cookies(self):
        response = self.browser_login()
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('access', response.data)  # tokens only travel in cookies

        access = response.cookies[settings.AUTH_COOKIE_ACCESS]
        refresh = response.cookies[settings.AUTH_COOKIE_REFRESH]
        for cookie in (access, refresh):
            self.assertTrue(cookie['httponly'])
            self.assertEqual(cookie['samesite'], 'Lax')
            self.assertEqual(bool(cookie['secure']), not settings.DEBUG)
        self.assertEqual(access['path'], '/')
        self.assertEqual(refresh['path'], '/api/v1/auth/')
        self.assertEqual(int(access['max-age']), 15 * 60)
        self.assertEqual(int(refresh['max-age']), 7 * 24 * 60 * 60)

    def test_login_requires_csrf(self):
        response = self.browser.post(reverse('login'), {'email': self.user.email, 'password': PASSWORD}, format='json')
        self.assertEqual(response.status_code, 403)

    def test_writes_require_csrf_reads_do_not(self):
        self.browser_login()
        self.assertEqual(self.browser.get(reverse('current_user')).status_code, 200)

        response = self.browser.patch(reverse('current_user'), {'name': 'New Name'}, format='json')
        self.assertEqual(response.status_code, 403)
        self.assertIn('CSRF', str(response.data['detail']))

        token = self.browser.cookies[settings.CSRF_COOKIE_NAME].value
        response = self.browser.patch(
            reverse('current_user'), {'name': 'New Name'}, format='json', headers={'X-CSRFToken': token})
        self.assertEqual(response.status_code, 200)

    def test_csrf_needed_for_logout_and_refresh(self):
        self.browser_login()
        self.assertEqual(self.browser.post(reverse('logout')).status_code, 403)
        self.assertEqual(self.browser.post(reverse('token_refresh')).status_code, 403)

    def test_refresh_rotates_and_logout_clears_cookies(self):
        self.browser_login()
        token = self.browser.cookies[settings.CSRF_COOKIE_NAME].value
        old_refresh = self.browser.cookies[settings.AUTH_COOKIE_REFRESH].value

        response = self.browser.post(reverse('token_refresh'), headers={'X-CSRFToken': token})
        self.assertEqual(response.status_code, 200)
        self.assertNotEqual(response.cookies[settings.AUTH_COOKIE_REFRESH].value, old_refresh)

        response = self.browser.post(reverse('logout'), headers={'X-CSRFToken': token})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.cookies[settings.AUTH_COOKIE_ACCESS].value, '')
        self.assertEqual(response.cookies[settings.AUTH_COOKIE_REFRESH]['path'], '/api/v1/auth/')


class PasswordResetTests(UnboxAPITestCase):

    def setUp(self):
        super().setUp()
        self.user = make_user()

    def request_reset(self, email):
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(reverse('password_reset'), {'email': email}, format='json')

    def link_params(self):
        body = links_in_last_email(mail.outbox)
        return dict(re.findall(r'[?&](uid|token)=([\w:-]+)', body))

    def confirm(self, uid, token, password=NEW_PASSWORD):
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(reverse('password_reset_confirm'),
                                    {'uid': uid, 'token': token, 'new_password': password}, format='json')

    def test_full_flow(self):
        refresh = login(self.client, self.user)
        response = self.request_reset(self.user.email.upper())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(mail.outbox[-1].to, [self.user.email])

        params = self.link_params()
        response = self.confirm(params['uid'], params['token'])
        self.assertEqual(response.status_code, 200)

        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(NEW_PASSWORD))
        self.assertTrue(BlacklistedToken.objects.filter(token__jti=refresh['jti']).exists())
        self.assertIn('password was changed', mail.outbox[-1].subject)

        # the link works once
        self.assertEqual(self.confirm(params['uid'], params['token'], 'Yet-Another-Passphrase-7').status_code, 400)

    def test_same_answer_for_unknown_or_blocked_accounts(self):
        blocked = [make_user(is_active=False).email, make_user(approval_status='pending').email, 'nobody@example.test']
        for email in blocked:
            with self.subTest(email=email):
                response = self.request_reset(email)
                self.assertEqual(response.status_code, 200)
        self.assertEqual(mail.outbox, [])

    def test_bad_links_and_weak_passwords(self):
        self.request_reset(self.user.email)
        params = self.link_params()
        self.assertEqual(self.confirm(params['uid'], 'bad-token').status_code, 400)
        self.assertEqual(self.confirm('garbage', params['token']).status_code, 400)
        response = self.confirm(params['uid'], params['token'], password='12345')
        self.assertEqual(response.status_code, 400)
        self.assertIn('new_password', response.data)

    def test_throttled(self):
        with throttle_rates(account_email='2/hour'):
            codes = [self.request_reset(self.user.email).status_code for _ in range(3)]
        self.assertEqual(codes, [200, 200, 429])

    def test_change_password_keeps_this_session(self):
        old_refresh = self.login(self.user)
        response = self.client.post(reverse('change_password'),
                                    {'current_password': PASSWORD, 'new_password': NEW_PASSWORD}, format='json')
        self.assertEqual(response.status_code, 200)
        self.assertIn(settings.AUTH_COOKIE_ACCESS, response.cookies)
        self.assertTrue(BlacklistedToken.objects.filter(token__jti=old_refresh['jti']).exists())

        wrong = self.client.post(reverse('change_password'),
                                 {'current_password': 'nope', 'new_password': 'Something-Else-99'}, format='json')
        self.assertEqual(wrong.status_code, 400)


class EmailChangeTests(UnboxAPITestCase):

    def setUp(self):
        super().setUp()
        self.user = make_user(email='old@example.test')
        self.login(self.user)

    def request_change(self, new_email, password=PASSWORD):
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(reverse('change_email'),
                                    {'new_email': new_email, 'current_password': password}, format='json')

    def confirm(self, token):
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(reverse('change_email_confirm'), {'token': token}, format='json')

    def token_from_email(self):
        return re.search(r'token=([\w:-]+)', links_in_last_email(mail.outbox)).group(1)

    def test_full_flow(self):
        response = self.request_change('New@Example.test')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(mail.outbox[-1].to, ['new@example.test'])
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, 'old@example.test')  # nothing changes until confirmed

        token = self.token_from_email()
        response = self.confirm(token)
        self.assertEqual(response.status_code, 200)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, 'new@example.test')
        self.assertEqual(mail.outbox[-1].to, ['old@example.test'])  # notice to the old address

        self.assertEqual(self.confirm(token).status_code, 400)  # single use

    def test_request_validation(self):
        make_user(email='taken@example.test')
        cases = {
            'current_password': ('fresh@example.test', 'wrong'),
            'new_email': ('TAKEN@example.test', PASSWORD),
        }
        for field, (email, password) in cases.items():
            with self.subTest(field=field):
                response = self.request_change(email, password)
                self.assertEqual(response.status_code, 400)
                self.assertIn(field, response.data)
        self.assertEqual(self.request_change('old@example.test').status_code, 400)
        self.assertEqual(mail.outbox, [])

    def test_address_taken_before_confirming(self):
        self.request_change('race@example.test')
        token = self.token_from_email()
        make_user(email='race@example.test')
        self.assertEqual(self.confirm(token).status_code, 400)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, 'old@example.test')

    def test_tampered_token(self):
        self.request_change('fresh@example.test')
        self.assertEqual(self.confirm(self.token_from_email() + 'x').status_code, 400)
        self.assertEqual(self.confirm('').status_code, 400)
