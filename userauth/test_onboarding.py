from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from .models import Profile
from .templatetags.custom_tags import has_custom_photo


class OnboardingTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="newuser")
        Profile.objects.create(user=self.user, id_user=self.user.pk)
        self.client.force_login(self.user)

    def test_legacy_placeholders_are_not_custom_photos(self):
        self.assertFalse(has_custom_photo(None))
        self.assertFalse(has_custom_photo("blank_profile-pictures.png"))
        self.assertFalse(has_custom_photo("blank-cover.png"))
        self.assertTrue(has_custom_photo("profile_images/photo.png"))

    def test_profile_and_edit_page_do_not_use_missing_defaults(self):
        for url in (reverse("profile", args=[self.user.username]), reverse("edit_profile")):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertNotContains(response, 'src="/media/blank_profile-pictures.png"')
                self.assertNotContains(response, 'src="/media/blank-cover.png"')

    def test_inbox_offers_explicit_notification_control(self):
        response = self.client.get(reverse("inbox"))
        self.assertContains(response, "Enable call notifications")
        self.assertContains(response, "permissionButton.addEventListener('click'")
