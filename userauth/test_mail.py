"""Exercise the complete Django -> Anymail -> Brevo request without sending mail."""
import json
import re
from datetime import timedelta
from unittest.mock import patch

import requests
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from .models import OTPToken, Profile

REQUEST_URL = '/settings/delete-request/'
VERIFY_URL = '/settings/delete-verify/'


def mailers(key='offline-test-key'):
    return {'default': {'BACKEND': 'userauth.mail.BrevoBackend',
                        'OPTIONS': {'api_key': key, 'timeout': (3.05, 8)}}}


def response(status, body):
    result = requests.Response()
    result.status_code = status
    result._content = json.dumps(body).encode()
    return result


@override_settings(
    MAILERS=mailers(),
    DEFAULT_FROM_EMAIL='Socialgram <sender@example.org>',
    BREVO_SENDER_EMAIL='sender@example.org',
    PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'],
    CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
                        'LOCATION': 'socialgram-mail-test'}},
    STORAGES={'default': {'BACKEND': 'django.core.files.storage.InMemoryStorage'},
              'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'}},
)
class BrevoTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='reader', email='reader@example.org',
                                             password='local-test-only')
        Profile.objects.create(user=self.user, id_user=self.user.pk)
        self.client.force_login(self.user)
        http = patch('requests.sessions.Session.request')
        self.request = http.start()
        self.addCleanup(http.stop)
        self.request.return_value = response(201, {'messageId': '<accepted@example.org>'})
        self.addCleanup(cache.clear)

    def payload(self):
        self.request.assert_called_once()
        args = self.request.call_args.kwargs
        self.assertEqual(args['url'], 'https://api.brevo.com/v3/smtp/email')
        self.assertEqual(args['method'].upper(), 'POST')
        self.assertEqual(args['timeout'], (3.05, 8))
        self.assertEqual(args['headers']['api-key'], 'offline-test-key')
        data = json.loads(args['data'])
        self.assertEqual(data['sender']['email'], 'sender@example.org')
        self.assertEqual(data['to'], [{'email': self.user.email}])
        return data

    def test_acceptance_hash_and_cooldown(self):
        result = self.client.post(REQUEST_URL, {'email': 'stranger@example.org'})
        self.assertRedirects(result, VERIFY_URL)
        payload = self.payload()
        code = re.search(r'\b\d{6}\b', payload['textContent']).group(0)
        active = OTPToken.objects.get(user=self.user)
        self.assertNotEqual(active.token, code)
        self.assertTrue(check_password(code, active.token))
        self.assertNotIn(code, str(active))
        again = self.client.post(REQUEST_URL, follow=True)
        self.assertContains(again, 'wait one minute')
        self.request.assert_called_once()
        self.assertEqual(OTPToken.objects.count(), 1)
        result = self.client.post(VERIFY_URL, {'otp': code})
        self.assertEqual(result.status_code, 302)
        self.assertFalse(User.objects.filter(pk=self.user.pk).exists())

    def test_password_reset_uses_same_https_backend(self):
        self.client.logout()
        result = self.client.post('/password_reset/', {'email': self.user.email})
        self.assertRedirects(result, '/password_reset/done/', fetch_redirect_response=False)
        self.assertIn('/reset/', self.payload()['textContent'])
        self.assertFalse(OTPToken.objects.exists())

    def test_rejections_are_visible_and_logs_are_redacted(self):
        for status in (401, 403, 429, 503):
            with self.subTest(status=status):
                self.request.return_value = response(status, {'message': 'private provider details'})
                with self.assertLogs('userauth.views', level='WARNING') as entries:
                    result = self.client.post(REQUEST_URL, follow=True)
                self.assertContains(result, 'could not send a new code')
                self.assertFalse(OTPToken.objects.exists())
                log = ' '.join(entries.output)
                self.assertIn(f'HTTP {status}', log)
                for value in ('private provider details', self.user.email, 'offline-test-key'):
                    self.assertNotIn(value, log)
                    self.assertNotIn(value, str(result.context['messages']))

    @override_settings(MAILERS=mailers(''))
    def test_missing_key(self):
        with self.assertLogs('userauth.views', level='WARNING') as log:
            result = self.client.post(REQUEST_URL, follow=True)
        self.assertIn('BREVO_API_KEY', log.output[0])
        self.assertContains(result, 'could not send a new code')
        self.request.assert_not_called()
        self.assertFalse(OTPToken.objects.exists())

    @override_settings(BREVO_SENDER_EMAIL='')
    def test_missing_sender(self):
        with self.assertLogs('userauth.views', level='WARNING'):
            result = self.client.post(REQUEST_URL, follow=True)
        self.assertContains(result, 'could not send a new code')
        self.request.assert_not_called()
        self.assertFalse(OTPToken.objects.exists())

    def test_bad_address_and_unauthenticated_request(self):
        self.user.email = 'invalid'
        self.user.save()
        self.assertContains(self.client.post(REQUEST_URL, follow=True), 'valid email address')
        self.client.logout()
        self.assertEqual(self.client.post(REQUEST_URL).status_code, 302)
        self.request.assert_not_called()

    def test_failed_resend_preserves_previous_code_then_replaces_it(self):
        first = OTPToken.objects.create(user=self.user, token=make_password('135790'))
        OTPToken.objects.filter(pk=first.pk).update(created_at=timezone.now() - timedelta(minutes=2))
        self.request.side_effect = requests.Timeout()
        with self.assertLogs('userauth.views', level='WARNING'):
            result = self.client.post(REQUEST_URL, follow=True)
        self.assertContains(result, 'could not send a new code')
        self.assertEqual(OTPToken.objects.get().pk, first.pk)
        self.request.side_effect = None
        self.assertRedirects(self.client.post(REQUEST_URL), VERIFY_URL)
        self.assertNotEqual(OTPToken.objects.get().pk, first.pk)

    def test_expiry_and_attempt_limit(self):
        token = OTPToken.objects.create(user=self.user, token=make_password('123456'))
        OTPToken.objects.filter(pk=token.pk).update(created_at=timezone.now() - timedelta(minutes=11))
        self.assertContains(self.client.post(VERIFY_URL, {'otp': '123456'}, follow=True), 'no longer valid')
        self.assertFalse(OTPToken.objects.exists())
        OTPToken.objects.create(user=self.user, token=make_password('123456'))
        for _ in range(4):
            self.assertContains(self.client.post(VERIFY_URL, {'otp': '000000'}), 'Incorrect code')
        result = self.client.post(VERIFY_URL, {'otp': '000000'}, follow=True)
        self.assertContains(result, 'Too many incorrect attempts')
        self.assertFalse(OTPToken.objects.exists())
        self.assertTrue(User.objects.filter(pk=self.user.pk).exists())
