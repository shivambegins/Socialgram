"""Regression tests for page boundaries, rendering and database round trips."""
import json
from datetime import timedelta
from unittest.mock import patch

import requests
from django.contrib.auth.models import User
from django.core.cache import cache
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework.test import APIClient

from .models import (
    Comment, Connection, DailyScreenTime, GroupMember, GroupMessage, Like, Message,
    MessageGroup, Notification, Post, PostView, Profile, Share,
)
from .queries import POSTS_PER_PAGE, direct_previews
from .views import get_suggested_users


def member(name):
    user = User.objects.create(username=name)
    Profile.objects.create(user=user, id_user=user.pk, name=name)
    return user


@override_settings(
    CACHES={'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
                        'LOCATION': 'socialgram-test'}},
    STORAGES={'default': {'BACKEND': 'django.core.files.storage.InMemoryStorage'},
              'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'}},
)
class PageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.me = member('reader')
        cls.author = member('writer')

    def setUp(self):
        self.client.force_login(self.me)
        cache.set('trending_news', [])
        self.addCleanup(cache.delete, 'trending_news')

    def page(self, path, budget):
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(path)
        self.assertEqual(response.status_code, 200, path)
        self.assertLessEqual(len(queries), budget, f'{path} used {len(queries)} queries')
        return response

    def test_equal_timestamps_insert_and_round_trip(self):
        Post.objects.bulk_create([Post(user=self.author) for _ in range(2 * POSTS_PER_PAGE + 1)])
        Post.objects.update(created_AT=timezone.now() - timedelta(days=1))
        expected = list(Post.objects.order_by('-pk').values_list('pk', flat=True))
        first = self.page('/', 19)
        self.assertEqual([p.pk for p in first.context['posts']], expected[:20])
        self.assertIsNone(first.context['newer_url'])
        self.assertSetEqual(set(PostView.objects.values_list('post_id', flat=True)), set(expected[:20]))
        Post.objects.create(user=self.me)
        middle = self.page('/' + first.context['older_url'], 19)
        end = self.page('/' + middle.context['older_url'], 19)
        self.assertEqual([p.pk for p in middle.context['posts'] + end.context['posts']], expected[20:])
        self.assertIsNone(end.context['older_url'])
        back = self.page('/' + middle.context['newer_url'], 19)
        self.assertEqual([p.pk for p in back.context['posts']], expected[:20])
        self.assertIsNotNone(back.context['newer_url'])
        self.assertEqual(PostView.objects.count(), len(expected))

    def test_invalid_and_stale_links(self):
        Post.objects.bulk_create([Post(user=self.author) for _ in range(POSTS_PER_PAGE + 1)])
        response = self.page('/?older=bad-input', 19)
        self.assertEqual(len(response.context['posts']), POSTS_PER_PAGE)
        Post.objects.order_by('created_AT').first().delete()
        self.assertContains(self.page('/' + response.context['older_url'], 19), 'Latest posts')

    def test_profile_scope_and_views(self):
        Post.objects.bulk_create([Post(user=self.author) for _ in range(21)])
        Post.objects.create(user=self.me)
        response = self.page('/profile/writer/', 10)
        self.assertEqual(len(response.context['posts']), 20)
        self.assertTrue(all(p.user_id == self.author.pk for p in response.context['posts']))
        tail = self.page('/profile/writer/' + response.context['older_url'], 10)
        self.assertEqual(len(tail.context['posts']), 1)
        self.assertEqual(Profile.objects.get(user=self.author).view_count, 2)
        self.page('/profile/reader/', 10)
        self.assertEqual(Profile.objects.get(user=self.me).view_count, 0)
        self.assertFalse(PostView.objects.exists())

    def test_likes_comments_and_shares_are_independent(self):
        post = Post.objects.create(user=self.author)
        other = Post.objects.create(user=self.me)
        for i in range(3):
            Like.objects.create(post=post, user=member(f'fan{i}'))
        last = Like.objects.create(post=post, user=self.me)
        Share.objects.create(user=self.me, post=post)
        Comment.objects.create(user=self.me, post=other, text='Other thread')
        for i in range(21):
            Comment.objects.create(post=post, user=self.author, text=f'Thread item {i}')
        Comment.objects.create(post=post, user=self.me, text='<em>mine</em>')
        for path in ['/', '/profile/writer/']:
            response = self.page(path, 19)
            self.assertNotContains(response, 'Thread item')
            self.assertContains(response, 'More likes')
            obj = next(p for p in response.context['posts'] if p.pk == post.pk)
            self.assertEqual((obj.comment_count, obj.like_count, obj.share_count), (22, 4, 1))
            self.assertEqual(len(obj.preview), 3)
            self.assertEqual(response.context['liked_ids'], {post.pk})
            self.assertEqual(response.context['shared_ids'], {post.pk})
            cursor = obj.preview[-1].pk
            self.assertContains(response, f'/post/{post.pk}/likes/?after={cursor}')
        likes = self.page(f'/post/{post.pk}/likes/?after={cursor}', 4)
        self.assertEqual(likes.context['rows'], [last])
        self.assertNotContains(likes, 'More likes')
        url = f'/post/{post.pk}/comments/'
        first = self.page(url, 4)
        self.assertNotContains(first, 'Other thread')
        self.assertNotContains(first, '>delete<')
        self.assertEqual(len(first.context['rows']), 20)
        cursor = first.context['rows'][-1].pk
        self.assertContains(first, f'{url}?after={cursor}')
        tail = self.page(f'{url}?after={cursor}', 4)
        self.assertEqual(len(tail.context['rows']), 2)
        self.assertContains(tail, '&lt;em&gt;mine&lt;/em&gt;')
        self.assertContains(tail, '>delete<')
        for invalid in ['-1', 'bad', str(2**63)]:
            self.assertEqual(self.client.get(url + '?after=' + invalid).status_code, 400)
        self.client.logout()
        self.assertEqual(self.client.get(url).status_code, 302)

    def test_preview_ties_inbound_unread_and_isolation(self):
        peer = member('third')
        Message.objects.create(sender=self.author, recipient=self.me, text='unread')
        Message.objects.create(sender=self.author, recipient=self.me, text='read', is_read=True)
        latest = Message.objects.create(sender=self.me, recipient=self.author, text='reply')
        Message.objects.create(sender=self.author, recipient=peer, text='unrelated')
        Message.objects.update(created_at=timezone.now())
        with self.assertNumQueries(2):
            rows = direct_previews(self.me)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['last_msg'], latest)
        self.assertEqual(rows[0]['unread'], 1)
        response = self.page(f'/messages/{self.author.pk}/', 6)
        self.assertNotContains(response, 'unrelated')
        self.assertEqual(direct_previews(self.me)[0]['unread'], 0)
        self.assertFalse(Message.objects.get(pk=latest.pk).is_read)

    def test_empty_group_and_group_visibility(self):
        group = MessageGroup.objects.create(admin=self.me, name='members')
        GroupMember.objects.create(group=group, user=self.me)
        MessageGroup.objects.create(admin=self.author, name='private')
        rows = self.page('/messages/', 8).context['conversations']
        self.assertEqual(len(rows), 1)
        self.assertIsNone(rows[0]['last_msg'])
        GroupMessage.objects.create(group=group, sender=self.me, text='first')
        latest = GroupMessage.objects.create(group=group, sender=self.me, text='second')
        self.assertEqual(self.page('/messages/', 8).context['conversations'][0]['last_msg'], latest)

    def test_query_budgets_with_forty_posts_and_chats(self):
        for i in range(40):
            user = member(f'contact{i}')
            post = Post.objects.create(user=self.author, caption=f'post {i}')
            Comment.objects.create(post=post, user=user, text=f'comment {i}')
            Like.objects.create(post=post, user=self.me)
            Share.objects.create(post=post, user=self.me)
            Message.objects.create(sender=user, recipient=self.me, text=f'direct {i}')
            Message.objects.create(sender=self.author, recipient=self.me, text=f'chat {i}')
            Notification.objects.create(post=post, sender=user, recipient=self.me, notif_type='comment')
            if i % 4 == 0:
                group = MessageGroup.objects.create(admin=self.me, name=f'group {i}')
                GroupMember.objects.create(group=group, user=self.me)
                GroupMessage.objects.create(group=group, sender=self.me, text='Group')
        home = self.page('/', 19)
        self.assertEqual(len(home.context['conversations']), 5)
        self.assertEqual(len(home.context['posts']), 20)
        self.page('/profile/writer/', 10)
        self.assertEqual(len(self.page('/messages/', 8).context['conversations']), 51)
        self.page(f'/messages/{self.author.pk}/', 6)
        self.page('/notifications/', 5)
        self.assertFalse(Notification.objects.filter(is_read=False).exists())
        self.page('/settings/', 13)
        self.assertEqual(len(self.page('/api/posts/', 2).json()), 40)

    def test_suggestion_priority_and_wrap(self):
        team, nearby, other = member('team'), member('nearby'), member('other')
        Connection.objects.create(from_user=self.me, to_user=self.author)
        Connection.objects.create(from_user=self.author, to_user=team)
        Profile.objects.filter(user__in=[self.me, nearby]).update(location='Same place')
        self.me.refresh_from_db()
        with patch('userauth.views.random.randint', return_value=team.pk):
            rows = get_suggested_users(self.me)
        self.assertEqual(rows, [(team, 1), (nearby, 0), (other, 0)])

    @override_settings(CURRENTS_API_KEY='test-key')
    @patch('userauth.views.requests.get')
    def test_news_is_deferred_cached_and_optional(self, get):
        cache.delete('trending_news')
        get.return_value.json.return_value = {'articles': [
            {'title': 'A headline', 'url': 'https://example.org/story'},
        ]}
        self.assertContains(self.client.get('/'), 'data-news-url')
        get.assert_not_called()
        self.assertContains(self.client.get('/news/'), 'A headline')
        self.assertContains(self.client.get('/news/'), 'A headline')
        self.assertContains(self.client.get('/'), 'A headline')
        get.assert_called_once()
        cache.delete('trending_news')
        get.side_effect = requests.Timeout()
        self.assertContains(self.client.get('/news/'), 'No news available')

    def test_screen_time_range_and_addition(self):
        today = timezone.now().date()
        DailyScreenTime.objects.create(user=self.me, date=today - timedelta(days=6), time_seconds=120)
        DailyScreenTime.objects.create(user=self.me, date=today - timedelta(days=7), time_seconds=180)
        for _ in range(2):
            response = self.client.post('/settings/ping-time/', {'seconds': 30}, content_type='application/json')
            self.assertEqual(response.status_code, 200)
        context = self.page('/settings/', 13).context
        self.assertEqual(context['today_screen_time'], '0h 1m')
        self.assertEqual(json.loads(context['chart_data'])['data'], [2, 0, 0, 0, 0, 0, 1])

    def test_api_like_flags_and_list_contract(self):
        posts = [Post.objects.create(user=self.author) for _ in range(10)]
        Like.objects.create(user=self.me, post=posts[2])
        Like.objects.create(user=self.author, post=posts[3])
        api = APIClient()
        with self.assertNumQueries(1):
            public = api.get('/api/posts/').json()
        self.assertEqual(len(public), 10)
        self.assertFalse(any(row['is_liked'] for row in public))
        api.force_authenticate(user=self.me)
        with self.assertNumQueries(1):
            private = api.get('/api/posts/').json()
        self.assertEqual([row['id'] for row in private if row['is_liked']], [str(posts[2].pk)])
        self.assertEqual(private[0]['user']['username'], self.author.username)
