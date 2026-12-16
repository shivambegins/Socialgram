import logging
import random
import secrets
from datetime import timedelta

from django.contrib import messages as alerts
from django.contrib.auth.hashers import check_password, make_password
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.utils import timezone
from django.core.validators import validate_email
from django.forms import ImageField
from django.http import HttpResponseBadRequest, JsonResponse
from django.shortcuts import render, redirect, get_object_or_404
from django.urls import reverse
from django.contrib.auth.models import User
from django.contrib.auth import authenticate, login, logout
from django.db import transaction
from django.contrib.auth.decorators import login_required
from django.db.models import Q, Count, F, Avg
from django.views.decorators.http import require_POST
from django.conf import settings
from django.core.cache import cache
import requests
from .mail import DeliveryError
from .privacy import visible_to
from .queries import direct_previews, inbox_previews, post_page
from .signup import (
    SIGNUP_SESSION_KEY, SignupError, begin_signup, finish_signup, pending_signup,
    resend_signup, signup_ticket,
)
from .models import Profile, Post, Connection, Like, Comment, Notification, Message, Share, PostView, MessageGroup, GroupMember, GroupMessage, BlockedUser, OTPToken, DailyScreenTime, MemorableMoment, MeetingTranscript
# Create your views here.
def signup(request):
    if request.method == 'POST':
        username = request.POST.get('fnm', '')
        email = request.POST.get('emailid', '')
        try:
            pending = begin_signup(username, email,
                                   request.POST.get('pwd'), request.META.get('REMOTE_ADDR'))
        except SignupError as exc:
            return render(request, 'userauth/signup.html', {
                'invalid': str(exc), 'signup_username': username, 'signup_email': email,
            }, status=exc.status)
        request.session[SIGNUP_SESSION_KEY] = signup_ticket(pending)
        return redirect('signup_verify')

    return render(request, 'userauth/signup.html')


def signup_verify(request):
    ticket = request.session.get(SIGNUP_SESSION_KEY)
    try:
        pending = pending_signup(ticket)
    except SignupError:
        request.session.pop(SIGNUP_SESSION_KEY, None)
        return redirect('signup')

    context = {'email': pending.email}
    if request.method == 'POST':
        try:
            if request.POST.get('action') == 'resend':
                resend_signup(ticket, request.META.get('REMOTE_ADDR'))
                context['notice'] = 'A new code was sent.'
            else:
                finish_signup(ticket, request.POST.get('code'))
                request.session.pop(SIGNUP_SESSION_KEY, None)
                return redirect('login')
        except SignupError as exc:
            context['error'] = str(exc)
            return render(request, 'userauth/signup_verify.html', context, status=exc.status)
    return render(request, 'userauth/signup_verify.html', context)

def login_view(request):
    error = None
    if request.method == 'POST':
        fnm = request.POST.get('fnm')
        pwd = request.POST.get('pwd')
        user = authenticate(request, username=fnm, password=pwd)
        if user is not None:
            login(request, user)
            return redirect('/')
        else:
            error = "Invalid username or password"
    return render(request, 'userauth/login.html', {'error': error})
def logout_view(request):
    logout(request)
    return redirect('/login')
@login_required
@require_POST
def upload(request):
    caption = request.POST.get('captions', '').strip()
    image = request.FILES.get('image-upload')
    if len(caption) > Post._meta.get_field('caption').max_length:
        alerts.error(request, 'Keep your caption to 100 characters or fewer.')
    elif not caption and image is None:
        alerts.error(request, 'Write a caption or add a photo.')
    elif image is not None and image.size > 8 * 1024 * 1024:
        alerts.error(request, 'Choose a photo smaller than 8 MB.')
    else:
        try:
            image = ImageField(required=False).clean(image)
            if image is not None and image.image.format not in {'JPEG', 'PNG', 'GIF', 'WEBP'}:
                raise ValidationError('Unsupported photo format.')
        except ValidationError:
            alerts.error(request, 'Choose a valid JPG, PNG, GIF, or WebP photo.')
        else:
            Post.objects.create(user=request.user, image=image, caption=caption)
            return redirect('home')
    return redirect(reverse('home') + '#composer')


@login_required
def home(request):
    page = post_page(visible_to(Post.objects.all(), request.user, 'user_id'), request.user, request.GET)
    post_ids = [post.pk for post in page['posts']]
    viewed = set(PostView.objects.filter(
        user=request.user, post_id__in=post_ids
    ).values_list('post_id', flat=True))
    PostView.objects.bulk_create(
        [PostView(user=request.user, post_id=pk) for pk in post_ids if pk not in viewed],
        ignore_conflicts=True,
    )
    return render(request, 'main.html', {
        **page,
        'suggestions': get_suggested_users(request.user),
        'news': cache.get('trending_news'),
        'unread_notif_count': visible_to(
            Notification.objects.filter(recipient=request.user, is_read=False),
            request.user, 'sender_id',
        ).count(),
        'conversations': direct_previews(request.user, limit=5),
    })


@login_required
def find_users(request):
    query = request.GET.get('q', '').strip()
    connected_ids = set(Connection.objects.filter(from_user=request.user).values_list('to_user_id', flat=True))
    users_qs = (visible_to(User.objects.all(), request.user, 'pk')
                .exclude(id=request.user.id)
                .select_related('profile'))
    if query:
        users_qs = users_qs.filter(Q(username__icontains=query))
    # Build (user, mutual_count) pairs
    mutual_qs = (
        Connection.objects
        .filter(from_user_id__in=connected_ids, to_user__in=users_qs)
        .values('to_user_id')
        .annotate(cnt=Count('id'))
    )
    mutual_map = {row['to_user_id']: row['cnt'] for row in mutual_qs}
    users = [(u, mutual_map.get(u.id, 0)) for u in users_qs]
    return render(request, 'find_users.html', {
        'users': users,
        'connected_ids': connected_ids,
        'query': query,
    })

@login_required
def connect(request, user_id):
    target = get_object_or_404(visible_to(User.objects.all(), request.user, 'pk'), id=user_id)
    _, created = Connection.objects.get_or_create(from_user=request.user, to_user=target)
    if created:
        Notification.objects.create(
            recipient=target, sender=request.user, notif_type='follow'
        )
    return redirect(request.META.get('HTTP_REFERER', '/'))

@login_required
def like_post(request, post_id):
    post = get_object_or_404(visible_to(Post.objects.all(), request.user, 'user_id'), id=post_id)
    like, created = Like.objects.get_or_create(user=request.user, post=post)
    if not created:
        like.delete()
        post.no_likes = max(0, post.no_likes - 1)
    else:
        post.no_likes += 1
        if post.user != request.user:
            Notification.objects.create(
                recipient=post.user, sender=request.user, notif_type='like', post=post
            )
    post.save()
    return redirect(request.META.get('HTTP_REFERER', '/'))


def get_trending_news():
    news = cache.get('trending_news')
    if news is None:
        if not getattr(settings, 'CURRENTS_API_KEY', None):
            return []
        try:
            resp = requests.get(
                'https://newsapi.org/v2/top-headlines',
                params={
                    'apiKey': settings.CURRENTS_API_KEY,
                    'category': 'technology',
                    'language': 'en',
                    'pageSize': 5,
                },
                timeout=5,
            )
            resp.raise_for_status()
            articles = resp.json().get('articles') or []
            news = [item for item in articles if isinstance(item, dict)
                    and str(item.get('url')).startswith(('https://', 'http://'))][:5]
        except (requests.RequestException, ValueError, AttributeError, TypeError):
            news = []
        cache.set('trending_news', news, 60 * 30 if news else 60)
    return news

@login_required
def news_panel(request):
    # The optional external news request should never hold up the feed response.
    return render(request, 'news_items.html', {'news': get_trending_news()})


def get_suggested_users(user, limit=5):
    """Prefer mutuals and nearby members. Keep large connection sets in SQL."""
    connected = Connection.objects.filter(from_user=user).values('to_user_id')
    candidates = visible_to(User.objects.all(), user, 'pk').exclude(
        pk=user.pk
    ).exclude(pk__in=connected).select_related('profile')
    # Tier 1: mutual connections
    mutual_rows = (
        Connection.objects
        .filter(from_user_id__in=connected)
        .exclude(to_user=user)
        .exclude(to_user_id__in=connected)
        .filter(to_user_id__in=candidates.values('pk'))
        .values('to_user_id')
        .annotate(mutual_count=Count('to_user_id'))
        .order_by('-mutual_count')[:limit]
    )
    mutual_map = {row['to_user_id']: row['mutual_count'] for row in mutual_rows}
    suggested_ids = list(mutual_map.keys())
    tier1_users = list(User.objects.filter(id__in=suggested_ids).select_related('profile'))
    tier1_users.sort(key=lambda u: suggested_ids.index(u.id))
    suggestions = [(u, mutual_map[u.id]) for u in tier1_users]
    # Tier 2: same location
    if len(suggestions) < limit:
        try:
            location = user.profile.location
        except Profile.DoesNotExist:
            location = ''
        if location:
            nearby = candidates.filter(profile__location=location).exclude(pk__in=suggested_ids)
            suggestions.extend((u, 0) for u in nearby.order_by('pk')[:limit - len(suggestions)])
    # Seek from a random key and wrap once instead of randomly sorting every user.
    if len(suggestions) < limit:
        others = candidates.exclude(pk__in=[u.pk for u, _ in suggestions]).order_by('pk')
        pivot = random.randint(1, User.objects.order_by('-pk').values_list('pk', flat=True).first())
        for batch in (others.filter(pk__gte=pivot), others.filter(pk__lt=pivot)):
            suggestions.extend((u, 0) for u in batch[:limit - len(suggestions)])
            if len(suggestions) == limit:
                break
    return suggestions


# ── Comments ──────────────────────────────────────────────────────────────────

@login_required
def post_activity(request, post_id, *, likes=False):
    """Return one batch of reactions for a post visible in the public feed."""
    post = get_object_or_404(
        visible_to(Post.objects.only('pk'), request.user, 'user_id'), pk=post_id,
    )
    try:
        after = int(request.GET.get('after', 0))
        if not 0 <= after < 2**63:
            raise ValueError
    except ValueError:
        return HttpResponseBadRequest('Invalid activity cursor')
    model = Like if likes else Comment
    fields = ['user__username', 'created_at']
    if not likes:
        fields.append('text')
    size = 20
    visible_rows = visible_to(model.objects.filter(post=post, pk__gt=after), request.user, 'user_id')
    rows = list(visible_rows.select_related('user')
                .only(*fields).order_by('pk')[:size + 1])
    return render(request, 'post_activity.html', {
        'post': post, 'likes': likes, 'rows': rows[:size], 'more': len(rows) > size,
    })


@login_required
@require_POST
def add_comment(request, post_id):
    post = get_object_or_404(visible_to(Post.objects.all(), request.user, 'user_id'), id=post_id)
    text = request.POST.get('text', '').strip()
    if text:
        comment = Comment.objects.create(user=request.user, post=post, text=text)
        if post.user != request.user:
            Notification.objects.create(
                recipient=post.user, sender=request.user,
                notif_type='comment', post=post
            )
    return redirect(request.META.get('HTTP_REFERER', '/'))


@login_required
@require_POST
def delete_comment(request, comment_id):
    comment = get_object_or_404(Comment, id=comment_id, user=request.user)
    comment.delete()
    return redirect(request.META.get('HTTP_REFERER', '/'))


# ── Share ─────────────────────────────────────────────────────────────────────

@login_required
def share_post(request, post_id):
    post = get_object_or_404(visible_to(Post.objects.all(), request.user, 'user_id'), id=post_id)
    _, created = Share.objects.get_or_create(user=request.user, post=post)
    if created and post.user != request.user:
        Notification.objects.create(
            recipient=post.user, sender=request.user,
            notif_type='share', post=post
        )
    return redirect(request.META.get('HTTP_REFERER', '/'))


# ── Delete Post ───────────────────────────────────────────────────────────────

@login_required
@require_POST
def delete_post(request, post_id):
    post = get_object_or_404(Post, id=post_id, user=request.user)
    post.delete()
    return redirect('/')


# ── Notifications ─────────────────────────────────────────────────────────────

@login_required
def notifications_view(request):
    notifs = visible_to(
        Notification.objects.filter(recipient=request.user), request.user, 'sender_id',
    ).select_related('sender__profile')
    notifs.filter(is_read=False).update(is_read=True)
    return render(request, 'notifications.html', {'notifs': notifs})


# ── Direct Messages ───────────────────────────────────────────────────────────

@login_required
def inbox(request):
    """Show one row per conversation partner, with latest message preview."""
    user = request.user
    conversations = inbox_previews(user)
    all_users = visible_to(User.objects.all(), user, 'pk').exclude(id=user.id).only('id', 'username')
    return render(request, 'inbox.html', {'conversations': conversations, 'all_users': all_users})


@login_required
def conversation(request, user_id):
    partner = get_object_or_404(
        visible_to(User.objects.select_related('profile'), request.user, 'pk'),
        id=user_id, is_active=True,
    )
    messages = Message.objects.filter(
        Q(sender=request.user, recipient=partner) |
        Q(sender=partner, recipient=request.user)
    ).order_by('created_at', 'pk')
    # Mark received messages as read
    messages.filter(sender=partner, recipient=request.user, is_read=False).update(is_read=True)
    if request.method == 'POST':
        text = request.POST.get('text', '').strip()
        if text:
            Message.objects.create(sender=request.user, recipient=partner, text=text)
        return redirect('conversation', user_id=partner.id)
    return render(request, 'conversation.html', {'partner': partner, 'messages': messages})
# ── Groups ────────────────────────────────────────────────────────────────────

@login_required
def create_group(request):
    if request.method == 'POST':
        name = request.POST.get('name', '').strip()
        try:
            member_ids = {int(value) for value in request.POST.getlist('members')}
        except ValueError:
            return HttpResponseBadRequest('Invalid group members.')
        member_ids.discard(request.user.pk)
        if name and len(name) <= 100 and member_ids:
            members = visible_to(User.objects.filter(is_active=True), request.user, 'pk')
            allowed = set(members.filter(pk__in=member_ids).values_list('pk', flat=True))
            if allowed != member_ids:
                return HttpResponseBadRequest('One or more group members are unavailable.')
            with transaction.atomic():
                grp = MessageGroup.objects.create(name=name, admin=request.user)
                GroupMember.objects.bulk_create(
                    GroupMember(group=grp, user_id=uid) for uid in member_ids | {request.user.pk}
                )
            return redirect('group_conversation', group_id=grp.id)
    return redirect('inbox')

@login_required
def group_conversation(request, group_id):
    grp = get_object_or_404(MessageGroup, id=group_id)
    if not GroupMember.objects.filter(group=grp, user=request.user).exists():
        return redirect('inbox')
        
    messages = visible_to(grp.messages.all(), request.user, 'sender_id').select_related('sender')
    members = visible_to(grp.members.all(), request.user, 'user_id').select_related('user__profile')
    
    return render(request, 'group_conversation.html', {
        'group': grp,
        'messages': messages,
        'members': members,
    })

@login_required
def edit_post(request, post_id):
    post = get_object_or_404(Post, id=post_id, user=request.user)
    if request.method == 'POST':
        caption = request.POST.get('caption', '')
        if caption:
            post.caption = caption
            post.save()
    return redirect(request.META.get('HTTP_REFERER', 'home'))

@login_required
def profile(request, username):
    user = get_object_or_404(
        visible_to(User.objects.select_related('profile'), request.user, 'pk'), username=username,
    )
    if request.user.pk != user.pk and hasattr(user, 'profile'):
        Profile.objects.filter(user=user).update(view_count=F('view_count') + 1)
        user.profile.view_count += 1

    page = post_page(Post.objects.filter(user=user), request.user, request.GET)
    connected_ids = set(Connection.objects.filter(
        from_user=request.user, to_user=user
    ).values_list('to_user_id', flat=True))
    moments = MemorableMoment.objects.filter(user=user).order_by('-created_at')
    
    return render(request, 'profile.html', {
        'profile_user': user,
        **page,
        'connected_ids': connected_ids,
        'moments': moments
    })

@login_required
@require_POST
def merge_call(request):
    """Create a group call by merging the current 1-on-1 call with a new caller."""
    import json
    from django.http import JsonResponse
    
    current_partner_id = request.POST.get('current_partner_id')
    new_caller_id = request.POST.get('new_caller_id')
    
    if not current_partner_id or not new_caller_id:
        return JsonResponse({'error': 'Missing parameters'}, status=400)
    
    candidates = visible_to(User.objects.filter(is_active=True), request.user, 'pk')
    try:
        current_partner_id = int(current_partner_id)
        new_caller_id = int(new_caller_id)
    except ValueError:
        return JsonResponse({'error': 'Invalid participants'}, status=400)
    if len({request.user.pk, current_partner_id, new_caller_id}) != 3:
        return JsonResponse({'error': 'Choose two different participants'}, status=400)
    current_partner = get_object_or_404(candidates, id=current_partner_id)
    new_caller = get_object_or_404(
        visible_to(candidates, current_partner, 'pk'), id=new_caller_id,
    )
    
    # Create a new group for the merged call
    grp = MessageGroup.objects.create(
        name=f"Call: {request.user.username}, {current_partner.username}, {new_caller.username}",
        admin=request.user
    )
    GroupMember.objects.create(group=grp, user=request.user)
    GroupMember.objects.create(group=grp, user=current_partner)
    GroupMember.objects.create(group=grp, user=new_caller)
    
    return JsonResponse({
        'group_id': str(grp.id),
        'group_url': f'/messages/group/{grp.id}/?auto_join=audio'
    })






@login_required
def user_settings(request):
    user = request.user
    profile = user.profile
    
    total_posts = Post.objects.filter(user=user).count()
    total_likes_given = Like.objects.filter(user=user).count()
    total_comments_made = Comment.objects.filter(user=user).count()
    account_age = (timezone.now().date() - user.date_joined.date()).days
    
    # Calculate Screen Time
    import json
    today = timezone.now().date()
    
    recent = dict(DailyScreenTime.objects.filter(
        user=user, date__range=(today - timedelta(days=6), today)
    ).values_list('date', 'time_seconds'))
    today_seconds = recent.get(today, 0)
    today_str = f"{today_seconds // 3600}h {(today_seconds % 3600) // 60}m"
    
    agg = DailyScreenTime.objects.filter(user=user).aggregate(Avg('time_seconds'))
    avg_seconds = agg['time_seconds__avg'] or 0
    avg_str = f"{int(avg_seconds) // 3600}h {(int(avg_seconds) % 3600) // 60}m"
    
    # Last 7 days data for Graph
    labels = []
    data = []
    for i in range(6, -1, -1):
        day = today - timedelta(days=i)
        secs = recent.get(day, 0)
        labels.append(day.strftime('%a')) # 'Mon', 'Tue'
        data.append(round(secs / 60)) # In minutes for the graph
        
    chart_data = json.dumps({'labels': labels, 'data': data})
    
    liked_posts = visible_to(Post.objects.filter(like__user=user), user, 'user_id').order_by('-like__created_at')
    user_comments = visible_to(Comment.objects.filter(user=user), user, 'post__user_id').select_related(
        'post__user',
    ).order_by('-created_at')
    blocked_users = BlockedUser.objects.filter(blocker=user).select_related('blocked__profile')
    
    context = {
        'profile': profile,
        'total_posts': total_posts,
        'total_likes_given': total_likes_given,
        'total_comments_made': total_comments_made,
        'account_age': account_age,
        'today_screen_time': today_str,
        'avg_screen_time': avg_str,
        'chart_data': chart_data,
        'liked_posts': liked_posts,
        'user_comments': user_comments,
        'blocked_users': blocked_users,
    }
    return render(request, 'settings.html', context)

@login_required
@require_POST
def block_user(request, username):
    target_user = get_object_or_404(User, username=username)
    if target_user != request.user:
        with transaction.atomic():
            BlockedUser.objects.get_or_create(blocker=request.user, blocked=target_user)
            Connection.objects.filter(
                Q(from_user=request.user, to_user=target_user) |
                Q(from_user=target_user, to_user=request.user)
            ).delete()
    return redirect('user_settings')

@login_required
@require_POST
def unblock_user(request, username):
    target_user = get_object_or_404(User, username=username)
    BlockedUser.objects.filter(blocker=request.user, blocked=target_user).delete()
    return redirect('user_settings')

OTP_LIFETIME = timedelta(minutes=10)
RESEND_DELAY = timedelta(seconds=60)
MAX_OTP_ATTEMPTS = 5


def _deletion_codes(user):
    return OTPToken.objects.filter(user=user, purpose='delete_account').order_by('-created_at', '-pk')


@login_required
@require_POST
def request_account_deletion(request):
    user = request.user
    recipient = user.email.strip()
    try:
        validate_email(recipient)
    except ValidationError:
        alerts.error(request, 'Your account needs a valid email address to receive a code.')
        return redirect('user_settings')

    previous = _deletion_codes(user).first()
    if previous and previous.created_at > timezone.now() - RESEND_DELAY:
        alerts.info(request, 'Please wait one minute before requesting another code.')
        return redirect('verify_account_deletion')

    # Cover double clicks while the provider is still responding. The database
    # timestamp above enforces the cooldown across workers after a successful send.
    lock = f'delete-email-in-flight:{user.pk}'
    if not cache.add(lock, True, timeout=30):
        alerts.info(request, 'A code request is in progress. Please wait a moment.')
        return redirect('user_settings')
    try:
        code = str(100000 + secrets.randbelow(900000))
        sent = send_mail(
            'Socialgram account deletion code',
            f'Your Socialgram deletion code is {code}. It expires in 10 minutes.\n\n'
            'Never share this code. If you did not request deletion, ignore this email.',
            settings.DEFAULT_FROM_EMAIL,
            [recipient],
        )
        if sent != 1:
            raise DeliveryError('no message accepted')
        # Keep the previous code valid if delivery fails. Never hold a database
        # transaction open while waiting for the external service.
        with transaction.atomic():
            _deletion_codes(user).delete()
            OTPToken.objects.create(user=user, purpose='delete_account', token=make_password(code))
        return redirect('verify_account_deletion')
    except DeliveryError as exc:
        logging.getLogger(__name__).warning('Deletion email failed (%s)', exc)
        alerts.error(request, 'We could not send a new code. Please try again later.')
        if previous and previous.created_at > timezone.now() - OTP_LIFETIME:
            return redirect('verify_account_deletion')
        return redirect('user_settings')
    finally:
        cache.delete(lock)


@login_required
def verify_account_deletion(request):
    if request.method == 'POST':
        value = request.POST.get('otp', '').strip()
        with transaction.atomic():
            active = _deletion_codes(request.user).select_for_update().first()
            if not active or active.created_at <= timezone.now() - OTP_LIFETIME:
                if active:
                    active.delete()
                alerts.error(request, 'This code is no longer valid. Request a new code.')
                return redirect('user_settings')
            if len(value) == 6 and value.isascii() and value.isdigit() and check_password(value, active.token):
                request.user.delete()
                return redirect('login')
            active.failed_attempts += 1
            if active.failed_attempts >= MAX_OTP_ATTEMPTS:
                active.delete()
                alerts.error(request, 'Too many incorrect attempts. Request a new code.')
                return redirect('user_settings')
            active.save(update_fields=['failed_attempts'])
            alerts.error(request, 'Incorrect code. Check the latest email and try again.')
    return render(request, 'userauth/delete_account_verify.html')


@login_required
@require_POST
def ping_screen_time(request):
    try:
        import json
        data = json.loads(request.body)
        seconds = int(data.get('seconds', 0))
        if 0 < seconds <= 120:
            today = timezone.now().date()
            record, _ = DailyScreenTime.objects.get_or_create(user=request.user, date=today)
            DailyScreenTime.objects.filter(pk=record.pk).update(time_seconds=F('time_seconds') + seconds)
            return JsonResponse({'status': 'ok'})
    except:
        pass
    return JsonResponse({'status': 'error'}, status=400)



@login_required
def edit_profile(request):
    user = request.user
    profile = user.profile
    if request.method == 'POST':
        if 'update_profile' in request.POST:
            profile.bio = request.POST.get('bio', profile.bio)
            if request.POST.get('remove_profileimg') == 'true':
                profile.profileimg = 'blank_profile-pictures.png'
            elif 'profileimg' in request.FILES:
                profile.profileimg = request.FILES['profileimg']
                
            if request.POST.get('remove_coverimg') == 'true':
                profile.coverimg = 'blank-cover.png'
            elif 'coverimg' in request.FILES:
                profile.coverimg = request.FILES['coverimg']
            profile.save()
            return redirect('profile', username=user.username)
            
        elif 'add_moment' in request.POST:
            caption = request.POST.get('caption', '')
            if 'moment_file' in request.FILES:
                MemorableMoment.objects.create(
                    user=user,
                    file=request.FILES['moment_file'],
                    caption=caption
                )
            return redirect('edit_profile')
            
        elif 'delete_moment_id' in request.POST:
            moment_id = request.POST.get('delete_moment_id')
            MemorableMoment.objects.filter(id=moment_id, user=user).delete()
            return redirect('edit_profile')
            
    moments = MemorableMoment.objects.filter(user=user).order_by('-created_at')
    return render(request, 'edit_profile.html', {
        'profile': profile,
        'moments': moments
    })


@login_required
@require_POST
def save_meeting_transcript(request):
    import json
    from django.conf import settings as django_settings
    
    try:
        data = json.loads(request.body)
    except json.JSONDecodeError:
        data = request.POST
    
    raw_transcript = data.get('transcript', '')
    partner_name = data.get('partner_name', 'Unknown')
    duration = int(data.get('duration', 0))
    
    if not raw_transcript.strip():
        return JsonResponse({'error': 'Empty transcript'}, status=400)
    
    # Call Gemini API for AI summary
    ai_summary = ''
    try:
        from google import genai
        client = genai.Client(api_key=django_settings.GEMINI_API_KEY)
        
        prompt = f"""You are a professional meeting assistant. Analyze this meeting transcript and provide a clear, structured summary.

Meeting between: {request.user.username} and {partner_name}
Duration: {duration // 60} minutes {duration % 60} seconds

Transcript:
{raw_transcript}

Please provide:
1. **Meeting Summary** - A brief overview of what was discussed
2. **Key Points** - Bullet points of the main topics covered
3. **Action Items** - Any tasks or follow-ups mentioned
4. **Decisions Made** - Any decisions that were agreed upon

Keep the summary concise and professional."""
        
        response = client.models.generate_content(
            model='gemini-2.0-flash',
            contents=prompt
        )
        ai_summary = response.text
    except Exception as e:
        ai_summary = f'AI summary could not be generated: {str(e)}'
    
    # Save to database
    meeting = MeetingTranscript.objects.create(
        user=request.user,
        partner_name=partner_name,
        raw_transcript=raw_transcript,
        ai_summary=ai_summary,
        duration_seconds=duration
    )
    
    return JsonResponse({
        'status': 'success',
        'meeting_id': meeting.id,
        'summary': ai_summary
    })


@login_required
def meetings_dashboard(request):
    meetings = MeetingTranscript.objects.filter(user=request.user).order_by('-created_at')
    return render(request, 'meetings.html', {'meetings': meetings})


@login_required
def meeting_detail(request, meeting_id):
    meeting = get_object_or_404(MeetingTranscript, id=meeting_id, user=request.user)
    return render(request, 'meeting_detail.html', {'meeting': meeting})
