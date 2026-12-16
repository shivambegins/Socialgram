from channels.db import database_sync_to_async
from channels.testing import WebsocketCommunicator
from django.contrib.auth.models import AnonymousUser, User
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from rest_framework.test import APIClient

from .consumers import CallConsumer, ChatConsumer
from .models import BlockedUser, Message, Post, Profile
from .queries import direct_previews


class PrivacyTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user('owner', email='owner@example.org')
        self.other = User.objects.create_user('reader', email='reader@example.org')
        Profile.objects.create(user=self.owner, id_user=self.owner.pk)
        Profile.objects.create(user=self.other, id_user=self.other.pk)
        self.post = Post.objects.create(user=self.owner, caption='Owner article')
        self.detail = f'/api/posts/{self.post.pk}/'

    def test_public_author_summary_does_not_return_email(self):
        api = APIClient()
        authors = (api.get('/api/posts/').json()[0]['user'], api.get(self.detail).json()['user'])
        for author in authors:
            self.assertEqual(author, {'id': self.owner.pk, 'username': 'owner'})

    def test_only_owner_can_edit_or_delete_a_post(self):
        api = APIClient()
        api.force_authenticate(user=self.other)
        self.assertEqual(api.patch(self.detail, {'caption': 'Changed'}, format='json').status_code, 403)
        self.assertEqual(api.delete(self.detail).status_code, 403)
        self.post.refresh_from_db()
        self.assertEqual(self.post.caption, 'Owner article')
        api.force_authenticate(user=self.owner)
        self.assertEqual(api.patch(self.detail, {'caption': 'Updated'}, format='json').status_code, 200)
        self.assertEqual(api.delete(self.detail).status_code, 204)

    def test_block_hides_feed_profiles_activity_and_private_messages_in_both_directions(self):
        other_post = Post.objects.create(user=self.other, caption='Reader article')
        Message.objects.create(sender=self.other, recipient=self.owner, text='Prior conversation')
        BlockedUser.objects.create(blocker=self.other, blocked=self.owner)
        for viewer, peer, post in (
            (self.other, self.owner, self.post),
            (self.owner, self.other, other_post),
        ):
            with self.subTest(viewer=viewer.username):
                self.client.force_login(viewer)
                self.assertNotContains(self.client.get('/'), post.caption)
                self.assertEqual(self.client.get(reverse('profile', args=[peer.username])).status_code, 404)
                activity = reverse('post_comments', args=[post.pk])
                self.assertEqual(self.client.get(activity).status_code, 404)
                msg_url = reverse('conversation', args=[peer.pk])
                self.assertEqual(self.client.get(msg_url).status_code, 404)
                self.assertEqual(self.client.post(msg_url, {'text': 'Blocked message'}).status_code, 404)
                self.assertEqual(direct_previews(viewer), [])
                api = APIClient()
                api.force_authenticate(user=viewer)
                self.assertEqual(api.get(f'/api/posts/{post.pk}/').status_code, 404)
        self.assertEqual(Message.objects.count(), 1)

    def test_unblock_requires_post_and_restores_visibility(self):
        self.client.force_login(self.other)
        block = reverse('block_user', args=[self.owner.username])
        unblock = reverse('unblock_user', args=[self.owner.username])
        self.assertEqual(self.client.get(block).status_code, 405)
        self.assertEqual(self.client.post(block).status_code, 302)
        self.assertEqual(self.client.get(unblock).status_code, 405)
        self.assertTrue(BlockedUser.objects.exists())
        self.assertEqual(self.client.post(unblock).status_code, 302)
        self.assertFalse(BlockedUser.objects.exists())
        self.assertEqual(self.client.get(reverse('profile', args=[self.owner.username])).status_code, 200)


class WebsocketPrivacyTests(TransactionTestCase):
    def setUp(self):
        self.one = User.objects.create_user('one')
        self.two = User.objects.create_user('two')

    def socket(self, consumer, user):
        client = WebsocketCommunicator(consumer.as_asgi(), '/')
        client.scope.update(user=user, url_route={'kwargs': {'user_id': self.two.pk}})
        return client

    async def test_anonymous_and_blocked_connections_are_denied(self):
        client = self.socket(ChatConsumer, AnonymousUser())
        self.assertEqual(await client.connect(), (False, 4403))
        await client.disconnect()
        await BlockedUser.objects.acreate(blocker=self.two, blocked=self.one)
        for consumer in (ChatConsumer, CallConsumer):
            client = self.socket(consumer, self.one)
            self.assertEqual(await client.connect(), (False, 4403))
            await client.disconnect()

    async def test_block_takes_effect_on_an_open_chat_socket(self):
        client = self.socket(ChatConsumer, self.one)
        connected, _ = await client.connect()
        self.assertTrue(connected)
        await client.send_json_to({'text': 'Allowed'})
        self.assertEqual((await client.receive_json_from())['text'], 'Allowed')
        await BlockedUser.objects.acreate(blocker=self.two, blocked=self.one)
        await client.send_json_to({'text': 'Blocked'})
        self.assertEqual((await client.receive_output())['code'], 4403)
        await client.disconnect()
        self.assertEqual(await database_sync_to_async(Message.objects.count)(), 1)
