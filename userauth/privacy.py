from django.contrib.auth.models import User
from django.db.models import Case, F, Q, When

from .models import BlockedUser


def blocked_peer_ids(user_id):
    """Select both sides of the block relationship from the viewer's perspective."""
    return (
        BlockedUser.objects.filter(Q(blocker_id=user_id) | Q(blocked_id=user_id))
        .annotate(peer_id=Case(
            When(blocker_id=user_id, then=F('blocked_id')),
            default=F('blocker_id'),
        ))
        .values('peer_id')
    )


def visible_to(queryset, viewer, user_field):
    if not viewer.is_authenticated:
        return queryset
    return queryset.exclude(**{f'{user_field}__in': blocked_peer_ids(viewer.pk)})


def can_contact(user_id, peer_id):
    return (
        user_id is not None
        and User.objects.filter(pk=peer_id, is_active=True)
        .exclude(pk__in=blocked_peer_ids(user_id)).exists()
    )
