"""Page-sized queries shared by the feed, profile and message list."""
from urllib.parse import urlencode
from uuid import UUID

from django.contrib.auth.models import User
from django.db.models import (
    Case, Count, Exists, F, OuterRef, Prefetch, Q, Subquery, When, Window,
    prefetch_related_objects,
)
from django.db.models.functions import Coalesce, RowNumber
from django.utils.dateparse import parse_datetime
from django.utils.timezone import is_aware

from .models import Comment, GroupMessage, Like, Message, MessageGroup, Share
from .privacy import visible_to

POSTS_PER_PAGE = 20


def _page_link(direction, post):
    return '?' + urlencode({direction: f'{post.created_AT.isoformat()}_{post.pk}'})


def _boundary(params):
    for direction in ('older', 'newer'):
        value = params.get(direction)
        if not value:
            continue
        try:
            timestamp, key = value.rsplit('_', 1)
            date = parse_datetime(timestamp)
            if date and is_aware(date):
                return direction, date, UUID(key)
        except (ValueError, OverflowError):
            pass
    return None, None, None


def _count_for_post(rows):
    count = rows.order_by().values('post_id').annotate(total=Count('*')).values('total')
    return Coalesce(Subquery(count), 0)


def post_page(queryset, viewer, params):
    """Seek on timestamp and UUID. Fetch one extra key to detect the next page."""
    direction, date, key = _boundary(params)
    newer = direction == 'newer'
    if newer:
        queryset = queryset.filter(Q(created_AT__gt=date) | Q(created_AT=date, pk__gt=key))
    elif direction == 'older':
        queryset = queryset.filter(Q(created_AT__lt=date) | Q(created_AT=date, pk__lt=key))

    shares = visible_to(Share.objects.filter(post_id=OuterRef('pk')), viewer, 'user_id')
    likes = visible_to(Like.objects.filter(post_id=OuterRef('pk')), viewer, 'user_id')
    comments = visible_to(Comment.objects.filter(post_id=OuterRef('pk')), viewer, 'user_id')
    order = ('created_AT', 'pk') if newer else ('-created_AT', '-pk')
    posts = list(
        queryset.select_related('user__profile')
        .annotate(
            share_count=_count_for_post(shares),
            comment_count=_count_for_post(comments),
            like_count=_count_for_post(likes),
            shared_by_me=Exists(shares.filter(user=viewer)),
            liked_by_me=Exists(likes.filter(user=viewer)),
        )
        .order_by(*order)
        [:POSTS_PER_PAGE + 1]
    )
    extra = len(posts) > POSTS_PER_PAGE
    posts = posts[:POSTS_PER_PAGE]
    if newer:
        posts.reverse()

    # Preview only three names. Load the rest and all comment text on demand.
    preview = visible_to(Like.objects.all(), viewer, 'user_id').select_related('user').only(
        'post_id', 'user__username', 'created_at'
    ).order_by('pk')[:3]
    prefetch_related_objects(posts, Prefetch('like_set', queryset=preview, to_attr='preview'))
    has_newer = extra if newer else direction == 'older'
    has_older = newer or extra
    return {
        'posts': posts,
        'liked_ids': {p.pk for p in posts if p.liked_by_me},
        'shared_ids': {p.pk for p in posts if p.shared_by_me},
        'newer_url': _page_link('newer', posts[0]) if posts and has_newer else None,
        'older_url': _page_link('older', posts[-1]) if posts and has_older else None,
        'stale_page': bool(direction and not posts),
    }


def direct_previews(user, limit=None):
    """Get the latest message and inbound unread count in one pass per thread."""
    messages_by_peer = Message.objects.filter(Q(sender=user) | Q(recipient=user)).annotate(
        peer_id=Case(When(sender=user, then=F('recipient_id')), default=F('sender_id'))
    )
    threads = (
        visible_to(messages_by_peer, user, 'peer_id')
        .annotate(
            position=Window(RowNumber(), partition_by='peer_id',
                            order_by=[F('created_at').desc(), F('pk').desc()]),
            pending=Window(Count('pk', filter=Q(recipient=user, is_read=False)), partition_by='peer_id'),
        )
        .filter(position=1)
        .order_by('-created_at', '-pk')
    )
    messages = list(threads[:limit])
    # Only fetch profile data for the final previews (five on the home page).
    people = User.objects.select_related('profile').only(
        'id', 'username', 'profile__profileimg'
    ).in_bulk([m.peer_id for m in messages])
    return [
        {'partner': people[m.peer_id], 'last_msg': m, 'unread': m.pending, 'is_group': False}
        for m in messages if m.peer_id in people
    ]


def inbox_previews(user):
    rows = direct_previews(user)
    latest = visible_to(GroupMessage.objects.all(), user, 'sender_id').order_by('-created_at', '-pk')[:1]
    groups = MessageGroup.objects.filter(members__user=user).prefetch_related(
        Prefetch('messages', queryset=latest, to_attr='recent')
    )
    for group in groups:
        rows.append({
            'is_group': True, 'group': group, 'partner': group,
            'last_msg': group.recent[0] if group.recent else None, 'unread': 0,
        })
    rows.sort(key=lambda row: (row['last_msg'] or row['group']).created_at, reverse=True)
    return rows
