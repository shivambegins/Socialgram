from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from .mail import DeliveryError
from .models import PendingSignup, Profile
from .signup import MAX_ATTEMPTS


@override_settings(
    MAILERS={'default': {'BACKEND': 'django.core.mail.backends.locmem.EmailBackend'}},
    DEFAULT_FROM_EMAIL='sender@example.com',
    PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'],
    CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
                        'LOCATION': 'signup-email-tests'}},
)
@patch('userauth.signup.secrets.randbelow', return_value=2345)
class SignupVerificationTests(TestCase):
    registration = {'fnm': 'new_reader', 'emailid': 'reader@example.org', 'pwd': 'test-pass-123'}

    def setUp(self):
        cache.clear()

    def test_signup_and_login_require_a_single_use_code(self, random_code):
        self.assertRedirects(self.client.post('/signup/', self.registration), '/signup/verify/')
        self.assertEqual(mail.outbox[0].to, ['reader@example.org'])
        self.assertIn('002345', mail.outbox[0].body)
        self.assertNotEqual(PendingSignup.objects.get().password_hash, self.registration['pwd'])
        self.assertNotEqual(PendingSignup.objects.get().code_hash, '002345')
        self.assertFalse(User.objects.exists())
        self.assertEqual(self.client.post('/signup/verify/', {'code': '123456'}).status_code, 400)
        self.assertRedirects(self.client.post('/signup/verify/', {'code': '002345'}), '/login/')
        user = User.objects.get(username='new_reader')
        self.assertTrue(user.check_password(self.registration['pwd']))
        self.assertTrue(Profile.objects.filter(user=user).exists())
        self.assertFalse(PendingSignup.objects.exists())
        self.assertRedirects(self.client.post('/signup/verify/', {'code': '002345'}), '/signup/')

    def test_expiry_and_resend_replace_the_code(self, random_code):
        self.client.post('/signup/', self.registration)
        self.assertEqual(self.client.post('/signup/verify/', {'action': 'resend'}).status_code, 429)
        PendingSignup.objects.update(code_expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.client.post('/signup/verify/', {'code': '002345'}).status_code, 400)
        cache.clear()
        random_code.return_value = 987654
        self.assertContains(self.client.post('/signup/verify/', {'action': 'resend'}), 'A new code')
        self.assertEqual(self.client.post('/signup/verify/', {'code': '002345'}).status_code, 400)
        self.assertRedirects(self.client.post('/signup/verify/', {'code': '987654'}), '/login/')

    def test_too_many_wrong_codes_lock_the_challenge(self, random_code):
        self.client.post('/signup/', self.registration)
        for _ in range(MAX_ATTEMPTS):
            self.assertEqual(self.client.post('/signup/verify/', {'code': '000000'}).status_code, 400)
        self.assertContains(self.client.post('/signup/verify/', {'code': '002345'}),
                            'Request a new code', status_code=400)
        self.assertFalse(User.objects.exists())

    def test_delivery_failure_does_not_create_an_account_or_challenge(self, random_code):
        with patch('userauth.signup.send_mail', side_effect=DeliveryError('unavailable')):
            result = self.client.post('/signup/', self.registration)
        self.assertContains(result, 'could not send the code', status_code=503)
        self.assertFalse(User.objects.exists())
        self.assertFalse(PendingSignup.objects.exists())

    def test_api_cannot_register_without_verifying(self, random_code):
        result = self.client.post('/api/auth/register/', {
            'username': 'api_reader', 'email': 'api@example.org', 'password': 'test-pass-123',
        }, content_type='application/json')
        self.assertEqual(result.status_code, 202)
        self.assertFalse(User.objects.exists())
        data = {'ticket': result.json()['ticket'], 'code': '002345'}
        verify = '/api/auth/register/verify/'
        self.assertEqual(self.client.post(verify, data, content_type='application/json').status_code, 201)
        self.assertEqual(self.client.post(verify, data, content_type='application/json').status_code, 410)
