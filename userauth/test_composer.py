from io import BytesIO

from PIL import Image
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import Post, Profile


@override_settings(STORAGES={
    'default': {'BACKEND': 'django.core.files.storage.InMemoryStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
})
class ComposerTests(TestCase):
    def setUp(self):
        self.author = User.objects.create_user(username='composer-author')
        Profile.objects.create(user=self.author, id_user=self.author.pk)
        self.client.force_login(self.author)
        self.upload = reverse('upload')

    def test_empty_feed_does_not_create_posts(self):
        response = self.client.get(reverse('home'))
        self.assertContains(response, 'No posts to show yet.')
        self.assertContains(response, 'Create your first post')
        self.assertNotContains(response, '/media/blank_profile-pictures.png')
        self.assertNotContains(response, 'People to connect with')
        self.assertContains(response, 'aria-label="Mobile navigation"')
        self.assertFalse(Post.objects.exists())

    def test_empty_long_and_invalid_photo_submissions_do_not_create_posts(self):
        wrong_photo = SimpleUploadedFile('picture.png', b'not an image', content_type='image/png')
        for payload, error in [
            ({'captions': '  '}, 'Write a caption or add a photo.'),
            ({'captions': 'a' * 101}, 'Keep your caption to 100 characters or fewer.'),
            ({'captions': 'Hello', 'image-upload': wrong_photo}, 'Choose a valid JPG'),
        ]:
            with self.subTest(error=error):
                result = self.client.post(self.upload, payload, follow=True)
                self.assertContains(result, error)
                self.assertFalse(Post.objects.exists())

    def test_accepts_caption_or_verified_photo(self):
        self.assertRedirects(self.client.post(self.upload, {'captions': ' Hello '}), reverse('home'))
        pixels = BytesIO()
        Image.new('RGB', (4, 4), '#79efcc').save(pixels, format='PNG')
        photo = SimpleUploadedFile('picture.png', pixels.getvalue(), content_type='image/png')
        self.assertRedirects(self.client.post(self.upload, {'image-upload': photo}), reverse('home'))
        text_post = Post.objects.get(caption='Hello')
        photo_post = Post.objects.get(caption='')
        self.assertEqual(text_post.user, self.author)
        self.assertTrue(photo_post.image.name.endswith('.png'))
